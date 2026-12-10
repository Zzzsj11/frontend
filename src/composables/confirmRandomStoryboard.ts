import type { RandomGeneralStoryboardRequest } from '../types'
import { useAuthStore } from '../stores/auth'
import { confirmDialog } from '../composables/useConfirmDialog'
import {
  estimateVideoBatchCost,
  formatVideoEstimateUnitPrice,
  videoProviderForModel,
  videoEstimateUnitPrice,
  videoBalanceCheckRequired,
} from '../utils/videoBatchCost'
import { VIDEO_MODEL_OPTIONS } from '../generationModels'
export async function confirmRandomStoryboard(
  request: RandomGeneralStoryboardRequest,
  totalShots: number,
): Promise<boolean> {
  const auth = useAuthStore()
  const seconds = request.totalDuration * (request.groupCount ?? 1)
  const unitPrice = videoEstimateUnitPrice(request.videoModel)
  const { estimatedCost } = estimateVideoBatchCost([
    { duration: seconds, model: request.videoModel },
  ])
  if (!videoBalanceCheckRequired(request.videoModel)) {
    const confirmed = await confirmDialog({
      title: '确认批量生成视频',
      message: `本次将创建 ${request.groupCount ?? 1} 组，共 ${totalShots * (request.groupCount ?? 1)} 个视频片段，合计 ${seconds} 秒。将按平台积分计费，实际扣减以各模型任务最终结算为准。`,
      confirmText: '确定生成',
      cancelText: '取消',
    })
    return confirmed
  }
  const balance = await auth.loadBalance()
  if (!balance) throw new Error('余额暂不可用，请重试')
  const providerCode = videoProviderForModel(request.videoModel)
  const providerBalance =
    providerCode === 'runninghub' ? balance : (balance.providers?.[providerCode] ?? balance)
  const keyRemaining = providerBalance.key?.remaining
  const keyLabel = providerBalance.key?.keyName || providerBalance.key?.keyMasked || '当前视频 Key'
  const unlimited = Boolean(
    providerCode === 'yinghe' &&
    providerBalance.available &&
    providerBalance.key &&
    providerBalance.key.quotaAmt === null,
  )
  const usableRemaining =
    providerBalance.available && Number.isFinite(keyRemaining) ? Number(keyRemaining) : null
  if (!unlimited && usableRemaining == null) {
    const balanceError = providerBalance.keyError || providerBalance.message
    await confirmDialog({
      title: '余额查询失败',
      message: `本次预计费用 ¥${estimatedCost.toFixed(2)}，但 ${keyLabel} 的实时剩余额度暂时无法获取。${balanceError ? `\n查询原因：${balanceError}` : ''}\n\n请稍后重试，本次不会创建项目或提交视频任务。`,
      confirmText: '知道了',
      cancelText: '稍后处理',
      danger: true,
    })
    return false
  }
  if (!unlimited && usableRemaining !== null && usableRemaining + 1e-9 < estimatedCost) {
    await confirmDialog({
      title: '余额额度不足',
      message: `本次预计费用 ¥${estimatedCost.toFixed(2)}，${keyLabel} 当前剩余额度 ¥${usableRemaining.toFixed(2)}，尚缺 ¥${(estimatedCost - usableRemaining).toFixed(2)}。\n\n请先完成充值或提升子账号 Key 的余额上限后再试，本次不会创建项目或提交视频任务。`,
      confirmText: '知道了',
      cancelText: '稍后处理',
      danger: true,
    })
    return false
  }
  const remainingText =
    usableRemaining == null
      ? providerBalance.key?.remainingDisplay || '暂时无法获取，提交时将再次校验'
      : `¥${usableRemaining.toFixed(2)}${providerBalance.key?.stale ? '（缓存）' : ''}`
  const confirmed = await confirmDialog({
    title: '确认批量生成视频',
    message: `将生成 ${request.groupCount ?? 1} 组随机通用分镜，共约 ${seconds} 秒视频。\n\n计费模型：${VIDEO_MODEL_OPTIONS.find((option) => option.value === request.videoModel)?.label ?? request.videoModel}\n预估单价：¥${formatVideoEstimateUnitPrice(unitPrice)}/秒\n本次预估费用：¥${estimatedCost.toFixed(2)}\n${keyLabel} 剩余额度：${remainingText}\n\n实际费用以供应商最终用量为准，确认后将立即创建子项目并提交视频任务。`,
    confirmText: '确认生成',
    cancelText: '返回修改',
  })
  return confirmed
}
