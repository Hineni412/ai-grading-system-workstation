import type { ConfigAmbiguousAssetDecision, ConfigQuestionPreview, ConfigSource, ConfigSourceAsset } from '../../api/config-workspace'

type AssetKind = ConfigSourceAsset['asset_kind']

export function sourceQuestionBlocks(question: ConfigQuestionPreview, kind: AssetKind) {
  const content = question.rich_content
  return (kind === 'question' ? content?.question_blocks : content?.answer_blocks) ?? []
}

export function sourceQuestionAssetUrl(source: ConfigSource, questionId: string, kind: AssetKind): string {
  return '/api/sessions/' + source.session_id + '/config/sources/' + encodeURIComponent(source.source_id)
    + '/questions/' + encodeURIComponent(questionId) + '/assets/' + kind
}

export function configSourceAssets(source: ConfigSource): ConfigSourceAsset[] {
  if (source.assets !== undefined) return source.assets
  let automaticIndex = 0
  const automatic = source.questions.flatMap((question) => (['question', 'answer'] as const).flatMap((kind) => {
    const urls = sourceQuestionBlocks(question, kind).flatMap((block) => block.asset_urls)
    const hasAsset = kind === 'question' ? question.has_question_asset : question.has_answer_asset
    if (!urls.length && hasAsset) urls.push(sourceQuestionAssetUrl(source, question.question_id, kind))
    return urls.map((assetUrl) => ({
      asset_id: 'P' + ++automaticIndex,
      asset_url: assetUrl,
      assignment_state: 'automatic' as const,
      question_id: question.question_id,
      asset_kind: kind,
      candidate_question_ids: [],
    }))
  }))
  return [...automatic, ...(source.ambiguous_assets ?? []).map((asset) => ({
    asset_id: asset.candidate_id,
    asset_url: asset.asset_url,
    assignment_state: 'uncertain' as const,
    question_id: null,
    asset_kind: asset.source_section,
    candidate_question_ids: [asset.previous_question_id, asset.next_question_id],
  }))]
}

export function configAssetPlacement(asset: ConfigSourceAsset, decision?: ConfigAmbiguousAssetDecision) {
  return decision?.action === 'bind'
    ? { questionId: decision.question_id, assetKind: decision.asset_kind }
    : { questionId: asset.question_id, assetKind: asset.asset_kind }
}

export function configQuestionPreviewContent(
  question: ConfigQuestionPreview, kind: AssetKind, assignedUrls: readonly string[],
) {
  const allowed = new Set(assignedUrls)
  const rendered = new Set<string>()
  const blocks = sourceQuestionBlocks(question, kind).map((block) => {
    let html = block.html
    const asset_urls = block.asset_urls.filter((url) => allowed.has(url))
    if (html && /<img\b/i.test(html)) {
      const template = document.createElement('template')
      template.innerHTML = html
      let removed = false
      for (const image of template.content.querySelectorAll('img')) {
        const url = image.getAttribute('src')
        if (url && allowed.has(url)) {
          rendered.add(url)
        } else {
          image.remove()
          removed = true
        }
      }
      if (removed) html = template.innerHTML
    }
    if (!html) for (const url of asset_urls) rendered.add(url)
    return { ...block, html, asset_urls, asset_indexes: asset_urls.length ? block.asset_indexes : [] }
  })
  return { blocks, supplemental: [...allowed].filter((url) => !rendered.has(url)) }
}
