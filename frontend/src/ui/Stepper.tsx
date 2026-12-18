/** Progreso por pasos: los anteriores quedan hechos y el actual se anuncia como «paso actual». */
export function Stepper({ steps, current, label = "Progreso" }: { steps: readonly string[]; current: number; label?: string }) {
  return (
    <ol className="stepper" aria-label={label}>
      {steps.map((s, i) => (
        <li key={s} className={i < current ? "done" : i === current ? "current" : ""} aria-current={i === current ? "step" : undefined}>
          {s}
        </li>
      ))}
    </ol>
  );
}
