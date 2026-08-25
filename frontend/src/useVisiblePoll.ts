/** 标签页可见时按间隔拉一次；切走就停，切回来立刻补一枪。 */
import { useEffect, useRef } from "react";

export function useVisiblePoll(fn: () => void | Promise<void>, ms: number) {
  const fnRef = useRef(fn);
  fnRef.current = fn;

  useEffect(() => {
    let timer: ReturnType<typeof setInterval> | undefined;
    const tick = () => {
      void fnRef.current();
    };
    const arm = () => {
      if (timer) clearInterval(timer);
      timer = undefined;
      if (document.hidden) return;
      tick();
      timer = setInterval(tick, ms);
    };
    arm();
    document.addEventListener("visibilitychange", arm);
    return () => {
      if (timer) clearInterval(timer);
      document.removeEventListener("visibilitychange", arm);
    };
  }, [ms]);
}
