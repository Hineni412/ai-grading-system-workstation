"""Per-submission routing for the math board. Credentials never enter a plan or job."""
from __future__ import annotations

from functools import cached_property
from threading import Lock

from backend.llm.api_profiles import ApiProfileStorageError, get_api_profile_store, math_generation_enabled
from backend.llm.llm_client import LLMClient
from backend.model_profiles.content_generation import settings_for_profile
from question_bank.generation.board import Conflict, digest


def role_for(phase):
    return {"question": "question_generation", "blind_verify": "question_generation",
            "figure_stem": "question_generation", "figure_explanation": "question_generation",
            "analysis": "general", "links": "general"}[phase]


class GatewayModel:
    def __init__(self, client, model, profile_revision, *, settings=None):
        self._client = client
        self.settings = settings
        self.model = model
        self.profile = f"{model}@{profile_revision}"

    @cached_property
    def client(self):
        return self._client if self._client is not None else LLMClient(self.settings)

    def send(self, phase, messages, attempt_id, cancelled):
        from backend.llm import LLMRequestKind, usage_fields
        from backend.llm.diagnostics import response_text
        inputs = []
        for item in messages:
            content = item["content"]
            if isinstance(content, list):
                content = [{"type": "input_text", "text": content[0]["text"]},
                           {"type": "input_image", **content[1]["image_url"]}]
            inputs.append({"role": item["role"], "content": content})
        kind = (LLMRequestKind.QUESTION_GENERATION if role_for(phase) == "question_generation"
                else LLMRequestKind.TAGGING)
        result = self.client.config_gateway.responses(
            request_kind=kind, client=self.client.config_client, model=self.model,
            kwargs={"model": self.model, "input": inputs, "store": False, "max_output_tokens": 6000,
                    "text": {"format": {"type": "json_object"}}},
            request_id=attempt_id, allow_retry=False, should_stop=cancelled)
        return response_text(result), usage_fields(result)


class GenerationRoutes:
    def __init__(self, author, general):
        self.clients = {"question_generation": author, "general": general}
        self.models = {role: getattr(client, "model", client.profile) for role, client in self.clients.items()}
        revisions = {role: client.profile for role, client in self.clients.items()}
        self.profile = author.profile if author is general else f"{self.models['question_generation']}@{digest(revisions)[:20]}"

    def send(self, phase, messages, attempt_id, cancelled):
        return self.clients[role_for(phase)].send(phase, messages, attempt_id, cancelled)


def configured_routes():
    if not math_generation_enabled():
        return None
    try:
        profiles = get_api_profile_store().task_profiles()
        clients = {}
        for role in ("question_generation", "general"):
            profile = profiles[role]
            settings = settings_for_profile(profile)
            if not settings:
                return None
            revision = digest([profile.get("name"), settings.config_base_url,
                               settings.config_reasoning_effort, settings.policy_profile])[:20]
            clients[role] = GatewayModel(None, settings.config_model, revision, settings=settings)
        return GenerationRoutes(clients["question_generation"], clients["general"])
    except (ApiProfileStorageError, ValueError, OSError):
        return None


class GenerationDispatch:
    """Resolve late, pin the confirmed credentials in memory until the queued task finishes."""

    def __init__(self, manager, injected=None):
        self.manager = manager
        self.injected = injected
        self._pending = {}
        self._lock = Lock()

    def current(self):
        if self.injected is None:
            return configured_routes()
        if isinstance(self.injected, GenerationRoutes):
            return self.injected
        return GenerationRoutes(self.injected, self.injected)

    def submit(self, rid, routes):
        with self._lock:
            self._pending[rid] = routes

        def release():
            with self._lock:
                self._pending.pop(rid, None)
        try:
            return self.manager.submit("question_generation", {"run_id": rid}, on_complete=release)
        except Exception:
            release()
            raise

    def for_job(self, rid):
        with self._lock:
            routes = self._pending.get(rid)
        if routes is None:
            raise Conflict("本次模型会话已结束，请核对已保存的回执")
        return routes
