export function Dudu({ compact = false }: { compact?: boolean }) {
  return (
    <span className={compact ? 'dudu dudu--compact' : 'dudu'} aria-hidden="true">
      <span className="dudu-shadow" />
      <span className="dudu-leaf dudu-leaf--left" />
      <span className="dudu-leaf dudu-leaf--right" />
      <span className="dudu-arm dudu-arm--left" />
      <span className="dudu-arm dudu-arm--right" />
      <span className="dudu-body"><span className="dudu-face" /><span className="dudu-blush" /></span>
      <span className="dudu-foot dudu-foot--left" />
      <span className="dudu-foot dudu-foot--right" />
    </span>
  )
}
