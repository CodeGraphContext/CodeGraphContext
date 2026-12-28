import { useEffect, useRef } from "react";

/** Decorative feedback for a mouse. Keep the native cursor and focus indicators. */
export default function PointerGlow() {
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!ref.current) return;
    const glow = ref.current;
    const allowed = window.matchMedia(
      "(hover: hover) and (pointer: fine) and (prefers-reduced-motion: no-preference) and (forced-colors: none)"
    );
    let frame = 0;
    let x = 0;
    let y = 0;
    let interactive = false;

    function hide() {
      cancelAnimationFrame(frame);
      frame = 0;
      glow.style.opacity = "0";
    }

    function move(event: PointerEvent) {
      if (event.pointerType !== "mouse" || !(event.target instanceof Element)
          || event.target.closest("canvas, input, textarea, select, [contenteditable], [role=dialog]")) {
        hide();
        return;
      }
      x = event.clientX;
      y = event.clientY;
      interactive = Boolean(event.target.closest("a, button, [role=button]"));
      if (frame) return;
      frame = requestAnimationFrame(() => {
        frame = 0;
        glow.style.transform = `translate3d(${x}px, ${y}px, 0) scale(${interactive ? 1.4 : 1})`;
        glow.style.opacity = "1";
      });
    }

    function sync() {
      hide();
      document.removeEventListener("pointermove", move);
      if (allowed.matches) document.addEventListener("pointermove", move, { passive: true });
    }

    sync();
    allowed.addEventListener("change", sync);
    document.addEventListener("pointerleave", hide);
    document.addEventListener("keydown", hide);
    window.addEventListener("blur", hide);
    return () => {
      hide();
      allowed.removeEventListener("change", sync);
      document.removeEventListener("pointermove", move);
      document.removeEventListener("pointerleave", hide);
      document.removeEventListener("keydown", hide);
      window.removeEventListener("blur", hide);
    };
  }, []);

  return (
    <div
      ref={ref}
      aria-hidden="true"
      className="pointer-events-none fixed left-0 top-0 z-40 -ml-6 -mt-6 h-12 w-12 rounded-full opacity-0"
      style={{ background: "radial-gradient(circle, transparent 22%, #22d3ee24 40%, #a855f71c 56%, transparent 70%)" }}
    />
  );
}
