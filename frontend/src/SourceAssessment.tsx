import { type Inspection, type Quality } from './tasksApi'
import { blockedVerdict, toggleGap, type SourceVerdict } from './sourceInspection'
import { formatTime } from './videoTimeline'
import type { Segment } from './videoSelection'
import './sourceAssessment.css'

const titles: Record<SourceVerdict, string> = {
  cache: '可直接使用缓存', source: '可复用缓存原文', saved: '使用我的原文',
  captions: '可使用字幕', audio: '可尝试语音转写', repair: '使用字幕并补录',
  unknown: '来源待确认', restricted: '平台限制访问', unavailable: '暂无可用来源',
  noAudio: '当前来源没有可用音轨', missing: '未找到所选原文',
}

interface SummaryProps {
  result: Inspection
  verdict: SourceVerdict
  captionName: string
  selectedLanguage?: string
  modelName?: string
  clipped: boolean
  retry?: () => void
  importMedia?: () => void
}

export function SourceSummary({ result, verdict, captionName, selectedLanguage, modelName, clipped, retry, importMedia }: SummaryProps) {
  const blocked = blockedVerdict(verdict)
  const warning = blocked || verdict === 'unknown'
  const transcribe = verdict === 'audio' || verdict === 'repair'
  const uncertain = result.status === 'unknown' || result.status === 'restricted'
  const noCaptionsInRange = clipped && !uncertain && !selectedLanguage && !result.tracks.length
    && (verdict === 'audio' || verdict === 'unavailable')
  const trackText = selectedLanguage || (result.tracks.length ? result.tracks.length + ' 条' : uncertain ? '未确认' : '未检测到')
  const explanation = blocked && result.saved.length && verdict !== 'missing' ? '可在「原文来源」选择已保存的原文。'
    : verdict === 'missing' ? '请重新选择原文或调整生成范围。'
    : verdict === 'noAudio' ? '请改用可用的字幕或补充音视频。'
    : verdict === 'unknown' && !retry ? '将尝试使用原视频音轨。若平台限制访问，可补充音视频文件。'
    : warning ? result.error || '请重新检测或补充本地素材。'
    : verdict === 'audio' ? '生成时会向语音服务发送音频，可能产生转写费用。'
    : ''
  return <div className="source-check" data-tone={warning ? 'warn' : 'ok'} role="status">
    <div className="check-head">
      <strong>{titles[verdict]}</strong>
      {retry && <button type="button" className="text-button" onClick={retry}>重新检测</button>}
      {warning && importMedia && <button type="button" className="text-button" onClick={importMedia}>补充本地素材 →</button>}
    </div>
    <dl>
      <div><dt>{captionName}</dt><dd>{trackText}</dd></div>
      <div><dt>音轨</dt><dd>{{ available: '已检测到', unavailable: '未检测到', unknown: '待确认' }[result.audio]}</dd></div>
      {modelName && verdict !== 'cache' && <div><dt>生成模型</dt><dd>{modelName}</dd></div>}
      <div><dt>预计用量</dt><dd>{blocked ? '暂不可生成' : verdict === 'cache' ? '免费' :
        '1 次额度' + (transcribe ? ' · 另计转写' : verdict === 'unknown' ? ' · 转写待确认' : ' · 无需转写')}</dd></div>
    </dl>
    {noCaptionsInRange && <p>所选区间内没有可用字幕，可尝试调整生成范围。</p>}
    {explanation && <p>{explanation}</p>}
  </div>
}

interface QualityProps {
  quality: Quality
  audio: Inspection['audio']
  repair: Segment[]
  onChange?: (next: Segment[]) => void
  transcribe: () => void
  clipped: boolean
  cached: boolean
}

const gapNames = { head: '开头无字幕', middle: '中间空档', tail: '末尾无字幕' }

export function QualityReport({ quality, audio, repair, onChange, transcribe, clipped, cached }: QualityProps) {
  const { count, duplicates, out_of_order, out_of_bounds, sparse, gaps, last_second } = quality
  const notices = [
    duplicates > 0 && duplicates + ' 条疑似重复',
    out_of_order > 0 && out_of_order + ' 条时间乱序',
    out_of_bounds > 0 && out_of_bounds + ' 条时间越界',
    sparse && '字幕内容偏少',
    gaps.length > 0 && gaps.length + ' 处较长空档',
  ].filter(Boolean)
  const label = count + ' 条字幕' + (count ? ' · 最后一条起于 ' + formatTime(last_second) : '')
  const canRepair = audio !== 'unavailable' && !!onChange
  const seconds = repair.reduce((sum, [start, end]) => sum + end - start, 0)
  if (!notices.length) return <small className="caption-count">{label} · 未发现明显异常</small>
  return <section className="caption-review" aria-label="字幕质量">
    <div className="check-head"><strong>{gaps.length || sparse ? '字幕可能不完整' : '检查字幕时间与重复内容'}</strong><span>{label}</span></div>
    <p>{notices.join(' · ')}</p>
    {!!gaps.length && <>
      <p>空档也可能是静音或演示。{canRepair ? '请只勾选需要语音补录的区间。' : '请先补充含有音轨的文件，再选择补录区间。'}</p>
      <div className="caption-gaps" role="group" aria-label="选择补录区间">
        {gaps.map(gap => {
          const checked = repair.some(([a, b]) => a === gap.start && b === gap.end)
          return <label key={gap.start} data-selected={checked}>
            <input type="checkbox" disabled={!canRepair || (!checked && repair.length >= 10)} checked={checked}
              onChange={() => onChange?.(toggleGap(repair, gap))} />
            <span>{gapNames[gap.kind]}</span>
            <time>{formatTime(gap.start)} – {formatTime(gap.end)}</time>
          </label>
        })}
      </div>
    </>}
    <div className="check-head">
      <span>{repair.length ? '仅补录所选 ' + repair.length + ' 段 · ' + formatTime(seconds) : cached ? '当前优先复用缓存' : '保留现有字幕'}</span>
      {!!repair.length && <button type="button" className="text-button" onClick={() => onChange?.([])}>取消补录</button>}
      {audio !== 'unavailable' && <button type="button" className="text-button" onClick={transcribe}>
        {clipped ? '重新转写整个选区' : '全部重新转写'}
      </button>}
    </div>
    {!!repair.length && <p>生成时仅发送勾选区间的音频，可能产生转写费用。{audio === 'unknown' && '音轨尚未确认，补录可能失败。'}</p>}
    {cached && <p>以上检测针对当前字幕。补录或重新转写会跳过缓存，按新任务计费。</p>}
  </section>
}
