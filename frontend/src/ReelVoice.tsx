// Opciones de audio del reel: voz, velocidad, subtítulos y una muestra para ESCUCHAR antes de generar.
// El sistema no puede juzgar si una voz suena natural: eso lo decide quien escucha.
import { useEffect, useRef, useState } from "react";
import { creative, describeError, type VoiceCatalog } from "./api";
import { useSession } from "./session";

export type ReelAudio = { voice_id: string; speed: number; captions: boolean } | null;

export function ReelVoice({ value, onChange }: { value: ReelAudio; onChange: (v: ReelAudio) => void }) {
  const { run } = useSession();
  const [catalog, setCatalog] = useState<VoiceCatalog | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [sample, setSample] = useState("");
  const player = useRef<HTMLAudioElement>(null);

  useEffect(() => {
    void run((s) => creative.voices(s)).then(setCatalog).catch(() => undefined);
  }, [run]);
  useEffect(() => () => { if (sample) URL.revokeObjectURL(sample); }, [sample]);
  if (!catalog) return null;
  const current = catalog.voices.find((v) => v.id === value?.voice_id);
  const anyInstalled = catalog.voices.some((v) => v.installed);

  async function listen() {
    if (!value) return;
    setBusy(true);
    setError("");
    try {
      const { blob } = await run((s) => creative.voiceSample(s, value.voice_id, value.speed));
      const url = URL.createObjectURL(blob);
      setSample(url);
      setTimeout(() => void player.current?.play().catch(() => undefined), 50);
    } catch (e) {
      setError(describeError(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <fieldset className="picker">
      <legend>Audio del reel</legend>
      <label>Voz en off
        <select value={value?.voice_id ?? ""} onChange={(e) => onChange(e.target.value ? { voice_id: e.target.value, speed: value?.speed ?? 1, captions: value?.captions ?? true } : null)}>
          <option value="">Sin voz (reel mudo)</option>
          {catalog.voices.map((v) => <option key={v.id} value={v.id} disabled={!v.installed}>{v.label}{v.default ? " · recomendada" : ""}{v.installed ? "" : " · no instalada"}</option>)}
        </select>
      </label>
      {!anyInstalled ? <p className="muted small">Este servidor no tiene voces instaladas.</p> : null}
      {value ? (
        <>
          <label>Velocidad ({value.speed.toFixed(2)}×)
            <input type="range" min={catalog.min_speed} max={catalog.max_speed} step={0.05} value={value.speed} onChange={(e) => onChange({ ...value, speed: Number(e.target.value) })} />
          </label>
          <label className="check"><input type="checkbox" checked={value.captions} onChange={(e) => onChange({ ...value, captions: e.target.checked })} />Subtítulos sincronizados (el párrafo aprobado se muestra frase a frase)</label>
          <div className="row wrap">
            <button type="button" className="btn small" disabled={busy} onClick={() => void listen()}>{busy ? "Preparando muestra…" : "Escuchar muestra"}</button>
            {sample ? <audio ref={player} controls src={sample} aria-label="Muestra de la voz" /> : null}
          </div>
          {current ? (
            <p className="muted small">
              Licencia de la voz: <a href={current.licence_url} target="_blank" rel="noreferrer noopener">{current.licence}</a> (uso comercial permitido según su ficha oficial).
              Motor: {current.engine_detail}. Idioma: {current.locale}. Naturalidad: pendiente de tu evaluación. Se lee el texto aprobado; la dirección web se pronuncia como dominio. Escucha la muestra: la naturalidad la decides tú.
            </p>
          ) : null}
        </>
      ) : null}
      {error ? <p className="notice notice-error" role="alert">{error}</p> : null}
    </fieldset>
  );
}
