import { useEffect, useState } from "react";

type ApiStatus = "checking" | "ok" | "unavailable";

export function App() {
  const [status, setStatus] = useState<ApiStatus>("checking");

  useEffect(() => {
    const controller = new AbortController();
    fetch("/api/health", { signal: controller.signal })
      .then((r) => setStatus(r.ok ? "ok" : "unavailable"))
      .catch(() => {
        if (!controller.signal.aborted) setStatus("unavailable");
      });
    return () => controller.abort();
  }, []);

  return (
    <main>
      <h1>MarketPilot AI</h1>
      <p>Estado de la API: {status}</p>
    </main>
  );
}
