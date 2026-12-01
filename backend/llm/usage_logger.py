import datetime
import json
import os
from pathlib import Path

from path_manager import get_path_manager

LOG_FILE = Path("logs/llm_usage.jsonl")


def usage_log_path() -> Path:
    return get_path_manager().logs_dir / "llm_usage.jsonl"

def log_llm_usage(record: dict, *, log_file: Path | None = None) -> None:
    try:
        log_file = usage_log_path() if log_file is None else Path(log_file)
        os.makedirs(log_file.parent, exist_ok=True)
        # Ensure default fields are present
        default_record = {
            "timestamp": datetime.datetime.now().isoformat(),
            "request_id": "",
            "session_id": "",
            "exam_id": "",
            "student_id": "",
            "question_id": "",
            "question_type": "",
            "chain_type": "",
            "flow_type": "",
            "model": "",
            "actual_model_used": "",
            "api_base_url_masked": "",
            "thinking_type": "",
            "temperature": 0.0,
            "max_tokens": 0,
            "cache_mode": "",
            "context_id": "",
            "objective_config_used": False,
            "main_grading_config_used": False,
            "production_grading_model_used": False,
            "prompt_tokens": 0,
            "cached_tokens": 0,
            "completion_tokens": 0,
            "reasoning_tokens": 0,
            "total_tokens": 0,
            "image_count": 0,
            "image_width": None,
            "image_height": None,
            "image_file_size_kb": None,
            "max_image_width": None,
            "max_image_height": None,
            "total_image_file_size_kb": None,
            "prompt_chars": None,
            "system_prompt_chars": None,
            "user_prompt_chars": None,
            "response_chars": None,
            "latency_ms": 0,
            "success": False,
            "json_valid": False,
            "need_review": False,
            "auto_scored": False,
            "score": None,
            "max_score": None,
            "error_type": "",
            "error_message": ""
        }
        
        # Merge
        default_record.update(record)
        
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(json.dumps(default_record, ensure_ascii=False) + "\n")
    except Exception:
        print("Warning: Failed to log usage")
