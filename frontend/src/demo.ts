import { useEffect, useState } from "react";
import { api } from "./api";
import { useSession } from "./session";

/** true solo si la empresa activa es de demostración (dato del servidor). Por defecto, false. */
export function useIsDemo(): boolean {
  const { run, tenant } = useSession();
  const [demo, setDemo] = useState(false);
  useEffect(() => {
    let alive = true;
    setDemo(false);
    if (tenant?.id) {
      run((s) => api.workspace(s))
        .then((w) => alive && setDemo(w.is_demo))
        .catch(() => undefined);
    }
    return () => {
      alive = false;
    };
  }, [run, tenant?.id]);
  return demo;
}
