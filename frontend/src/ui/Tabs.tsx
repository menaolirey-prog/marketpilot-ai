/** Pestañas que cambian la vista dentro de una pantalla. */
export function Tabs<K extends string>({
  items,
  value,
  onChange,
  label,
}: {
  items: readonly (readonly [K, string])[];
  value: K;
  onChange: (key: K) => void;
  label: string;
}) {
  return (
    <nav className="tabs" aria-label={label}>
      {items.map(([key, text]) => (
        <button key={key} type="button" aria-current={value === key ? "page" : undefined} onClick={() => onChange(key)}>
          {text}
        </button>
      ))}
    </nav>
  );
}
