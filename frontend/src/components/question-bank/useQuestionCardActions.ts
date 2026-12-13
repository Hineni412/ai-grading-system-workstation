import { questionBankApi } from '../../api/question-bank'
import { useAssemblyStore } from '../../stores/assembly'
import { useQuestionBankStore } from '../../stores/question-bank'

export function useQuestionCardActions() {
  const bank = useQuestionBankStore()
  const assembly = useAssemblyStore()

  function isInBasket(questionId: number): boolean {
    return assembly.draft.basket_ids.includes(questionId)
  }

  async function toggleBasket(questionId: number): Promise<void> {
    if (assembly.loadState === 'idle') await assembly.load()
    if (assembly.loadState === 'loading' || assembly.loadState === 'error') return
    if (isInBasket(questionId)) await assembly.removeQuestion(questionId)
    else await assembly.addQuestions([questionId])
  }

  function loadAnswer(questionId: number, signal: AbortSignal) {
    const detail = bank.detail?.id === questionId ? bank.detail : undefined
    return questionBankApi.getAnswerPreview(questionId, signal, detail)
  }

  return { isInBasket, toggleBasket, loadAnswer }
}
