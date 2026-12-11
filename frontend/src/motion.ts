import {
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type RefObject,
} from "react";
import { gsap } from "gsap";

/* =========================================================================
   Motion Timing & Easing Constants (Matched to Approved CAD Motion Lab)
   ========================================================================= */

export const POINTER_SPRING_CONFIG = {
  pressScale: 0.962,
  pressDuration: 0.065,
  pressEase: "power2.out",
  releaseCommitDuration: 0.21,
  releaseCommitEase: "back.out(2.0)",
  releaseCancelDuration: 0.14,
  releaseCancelEase: "power2.out",
} as const;

export const STEPPER_GLIDE_CONFIG = {
  duration: 0.24,
  ease: "power3.out",
} as const;

export const GATE_AUDIT_TIMINGS = {
  staggerStep: 0.02,
  dotDuration: 0.045,
  ringDuration: 0.052,
  failNudgeDuration: 0.06,
  failNudgeX: -2,
  totalBudgetMs: 120,
} as const;

export const DRAWER_TIMINGS = {
  enterDuration: 0.22,
  exitDuration: 0.16,
  reducedEnterDuration: 0.12,
  reducedExitDuration: 0.11,
  offsetX: 14,
  enterEase: "power3.out",
  exitEase: "power2.out",
} as const;

export const SCHEME_A_TIMINGS = {
  outlineDuration: 0.24,
  outlineStagger: 0.013,
  centerDelay: 0.05,
  centerDuration: 0.22,
  centerStagger: 0.03,
  cavityDelay: 0.26,
  cavityDuration: 0.28,
  cavityStagger: 0.016,
  penCursorDuration: 0.32,
  penCursorFadeOut: 0.12,
  dimensionsDelay: 0.5,
  dimensionsStrokeDuration: 0.16,
  dimensionsStrokeStaggerAmount: 0.09,
  dimensionsTextDelay: 0.57,
  dimensionsTextDuration: 0.14,
  dimensionsTextStaggerAmount: 0.06,
  defpointsDotDuration: 0.14,
  defpointsDotStaggerAmount: 0.12,
  defpointsRingDuration: 0.24,
  defpointsRingStaggerAmount: 0.1,
  dwgTraceLoopDuration: 3.0,
  dwgTraceFadeIn: 0.22,
  dwgTraceFadeOut: 0.14,
  convergeDuration: 0.115,
  reducedConvergeDuration: 0.08,
  reducedOpacityDuration: 0.13,
} as const;

/* =========================================================================
   Environment & Media Preference Helpers
   ========================================================================= */

export function prefersReducedMotion(): boolean {
  if (
    typeof window === "undefined" ||
    typeof window.matchMedia !== "function"
  ) {
    return false;
  }
  return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

export function supportsFinePointer(): boolean {
  if (
    typeof window === "undefined" ||
    typeof window.matchMedia !== "function"
  ) {
    return false;
  }
  return window.matchMedia("(hover: hover) and (pointer: fine)").matches;
}

export function usePrefersReducedMotion(): boolean {
  const [reduced, setReduced] = useState<boolean>(() => prefersReducedMotion());

  useEffect(() => {
    if (
      typeof window === "undefined" ||
      typeof window.matchMedia !== "function"
    ) {
      return;
    }
    const media = window.matchMedia("(prefers-reduced-motion: reduce)");
    const sync = () => setReduced(media.matches);
    sync();
    media.addEventListener("change", sync);
    return () => media.removeEventListener("change", sync);
  }, []);

  return reduced;
}

/* =========================================================================
   Scheme A Real Backend Stage -> Drafting Phase Mapping
   ========================================================================= */

export type DraftingPhase =
  | "idle"
  | "preparing"
  | "outline"
  | "cavity"
  | "dimensions"
  | "validation"
  | "promotion"
  | "dwg_export"
  | "complete"
  | "failed";

const DRAFTING_PHASE_RANK: Record<DraftingPhase, number> = {
  idle: 0,
  preparing: 1,
  outline: 2,
  cavity: 3,
  dimensions: 4,
  validation: 5,
  promotion: 6,
  dwg_export: 7,
  complete: 8,
  failed: 9,
};

export function getDraftingPhaseRank(phase: DraftingPhase): number {
  return DRAFTING_PHASE_RANK[phase];
}

export function mapGenerationStageToDraftingPhase(
  stage: string | null | undefined,
  running: boolean | undefined,
  failed: boolean | undefined,
): DraftingPhase {
  if (failed) return "failed";
  if (!running) {
    return stage === "complete" ? "complete" : "idle";
  }
  switch (stage) {
    case "outline":
      return "outline";
    case "cavity":
      return "cavity";
    case "dimensions":
      return "dimensions";
    case "candidate":
    case "preview":
    case "validation":
      return "validation";
    case "promotion":
      return "promotion";
    case "dwg_export":
      return "dwg_export";
    case "complete":
      return "complete";
    case "queued":
    case "preparing":
    default:
      return "preparing";
  }
}

/* =========================================================================
   1. GSAP Pointer-Only Button Spring (Zero Movement on Keyboard Enter/Space)
   ========================================================================= */

export interface PointerEventLike {
  button?: number;
  pointerType?: string;
}

/**
 * Strictly allows primary mouse / pen pointer presses.
 * Keyboard Enter/Space never emits pointerdown and is always excluded.
 */
export function isSpringPointerEvent(event: PointerEventLike): boolean {
  return (
    event.button === 0 &&
    (event.pointerType === "mouse" || event.pointerType === "pen")
  );
}

export interface ButtonCandidateLike {
  disabled?: boolean;
  getAttribute?: (name: string) => string | null;
  classList?: { contains: (token: string) => boolean };
  dataset?: Record<string, string | undefined>;
}

export function isEligibleSpringButtonElement(
  button: ButtonCandidateLike | null | undefined,
): boolean {
  if (!button) return false;
  if (button.disabled) return false;
  if (button.getAttribute?.("aria-disabled") === "true") return false;
  if (button.classList?.contains("is-static")) return false;
  if (button.dataset?.motionStatic === "true") return false;
  return true;
}

export function findEligibleSpringButton(
  target: EventTarget | null,
): HTMLButtonElement | null {
  if (typeof Element === "undefined" || !(target instanceof Element)) {
    return null;
  }
  const btn = target.closest("button");
  if (!btn || !isEligibleSpringButtonElement(btn)) {
    return null;
  }
  return btn;
}

interface ActivePointerPress {
  button: HTMLButtonElement;
  cleanupLeave: () => void;
}

/**
 * Attach delegated document-level GSAP pointer-only button spring physics.
 * Returns a teardown function that removes all listeners and kills active tweens.
 */
export function attachPointerSpringPress(
  doc: Document = document,
  win: Window = window,
): () => void {
  const activePresses = new Map<number, ActivePointerPress>();
  const pressedButtons = new Set<HTMLButtonElement>();

  const releasePress = (pointerId: number, committed: boolean) => {
    const entry = activePresses.get(pointerId);
    if (!entry) return;
    activePresses.delete(pointerId);
    entry.cleanupLeave();

    const { button } = entry;
    pressedButtons.delete(button);

    if (!button.isConnected) {
      gsap.killTweensOf(button);
      return;
    }

    if (prefersReducedMotion() || !supportsFinePointer()) {
      gsap.killTweensOf(button);
      gsap.set(button, { clearProps: "transform" });
      return;
    }

    gsap.to(button, {
      scale: 1,
      duration: committed
        ? POINTER_SPRING_CONFIG.releaseCommitDuration
        : POINTER_SPRING_CONFIG.releaseCancelDuration,
      ease: committed
        ? POINTER_SPRING_CONFIG.releaseCommitEase
        : POINTER_SPRING_CONFIG.releaseCancelEase,
      overwrite: "auto",
      onComplete: () => {
        if (!pressedButtons.has(button) && button.isConnected) {
          gsap.set(button, { clearProps: "transform" });
        }
      },
    });
  };

  const releaseAll = (committed: boolean) => {
    for (const pointerId of Array.from(activePresses.keys())) {
      releasePress(pointerId, committed);
    }
  };

  const onPointerDown = (event: PointerEvent) => {
    if (prefersReducedMotion() || !supportsFinePointer()) return;
    if (!isSpringPointerEvent(event)) return;
    const button = findEligibleSpringButton(event.target);
    if (!button) return;

    // Release any stale press for the same pointerId before starting a new one.
    if (activePresses.has(event.pointerId)) {
      releasePress(event.pointerId, false);
    }

    const onLeave = () => releasePress(event.pointerId, false);
    button.addEventListener("pointerleave", onLeave, { once: true });

    activePresses.set(event.pointerId, {
      button,
      cleanupLeave: () => button.removeEventListener("pointerleave", onLeave),
    });
    pressedButtons.add(button);

    gsap.to(button, {
      scale: POINTER_SPRING_CONFIG.pressScale,
      duration: POINTER_SPRING_CONFIG.pressDuration,
      ease: POINTER_SPRING_CONFIG.pressEase,
      overwrite: "auto",
    });
  };

  const onPointerUp = (event: PointerEvent) => {
    releasePress(event.pointerId, true);
  };

  const onPointerCancel = (event: PointerEvent) => {
    releasePress(event.pointerId, false);
  };

  const onWindowBlur = () => {
    releaseAll(false);
  };

  // Guarantee zero scale movement if a button is activated via keyboard Enter/Space.
  const onClick = (event: MouseEvent) => {
    if (event.detail !== 0) return;
    const button = findEligibleSpringButton(event.target);
    if (!button) return;
    gsap.killTweensOf(button);
    gsap.set(button, { clearProps: "transform" });
  };

  doc.addEventListener("pointerdown", onPointerDown, true);
  doc.addEventListener("click", onClick, true);
  win.addEventListener("pointerup", onPointerUp, true);
  win.addEventListener("pointercancel", onPointerCancel, true);
  win.addEventListener("blur", onWindowBlur);

  return () => {
    doc.removeEventListener("pointerdown", onPointerDown, true);
    doc.removeEventListener("click", onClick, true);
    win.removeEventListener("pointerup", onPointerUp, true);
    win.removeEventListener("pointercancel", onPointerCancel, true);
    win.removeEventListener("blur", onWindowBlur);
    for (const { button, cleanupLeave } of activePresses.values()) {
      cleanupLeave();
      gsap.killTweensOf(button);
      if (button.isConnected) {
        gsap.set(button, { clearProps: "transform" });
      }
    }
    activePresses.clear();
    pressedButtons.clear();
  };
}

export function usePointerSpringPress(): void {
  useEffect(() => {
    if (typeof document === "undefined" || typeof window === "undefined") {
      return;
    }
    return attachPointerSpringPress(document, window);
  }, []);
}

/* =========================================================================
   2. Interruptible Stepper Indicator Glide (Step 1 <-> 2 <-> 3)
   ========================================================================= */

export interface BoxSizeLike {
  width: number;
  height: number;
}

/**
 * Guard ResizeObserver / resize callbacks so initial observation or same-size
 * notifications never kill an active 240ms stepper glide tween, while still
 * snapping on genuine container resizes or first reveal from display:none.
 */
export function shouldSnapStepperOnResize(
  previousSize: BoxSizeLike | null,
  nextSize: BoxSizeLike,
  isPositioned: boolean,
): boolean {
  if (nextSize.width <= 0 || nextSize.height <= 0) return false;
  if (!isPositioned) return true;
  if (!previousSize) return false;
  return (
    Math.abs(nextSize.width - previousSize.width) > 0.5 ||
    Math.abs(nextSize.height - previousSize.height) > 0.5
  );
}

export function useStepperGlide(
  containerRef: RefObject<HTMLElement | null>,
  indicatorRef: RefObject<HTMLElement | null>,
  activeStep: number,
): void {
  const positionedRef = useRef(false);
  const activeStepRef = useRef(activeStep);
  activeStepRef.current = activeStep;
  const lastSizeRef = useRef<BoxSizeLike | null>(null);

  const measureAndMove = (step: number, instant: boolean) => {
    const container = containerRef.current;
    const indicator = indicatorRef.current;
    if (!container || !indicator) return;

    const anchor = container.querySelector<HTMLElement>(
      `[data-step-anchor="${step}"]`,
    );
    if (!anchor) return;
    const containerRect = container.getBoundingClientRect();
    const anchorRect = anchor.getBoundingClientRect();
    if (containerRect.width <= 0 || anchorRect.width <= 0) return;

    lastSizeRef.current = {
      width: containerRect.width,
      height: containerRect.height,
    };

    const x = anchorRect.left - containerRect.left;
    const y = anchorRect.top - containerRect.top;
    const width = anchorRect.width;
    const height = anchorRect.height;

    const shouldSnap =
      instant || !positionedRef.current || prefersReducedMotion();
    positionedRef.current = true;

    if (shouldSnap) {
      gsap.killTweensOf(indicator);
      gsap.set(indicator, { x, y, width, height, opacity: 1 });
      return;
    }

    gsap.to(indicator, {
      x,
      y,
      width,
      height,
      opacity: 1,
      duration: STEPPER_GLIDE_CONFIG.duration,
      ease: STEPPER_GLIDE_CONFIG.ease,
      overwrite: "auto",
    });
  };
  const measureAndMoveRef = useRef(measureAndMove);
  measureAndMoveRef.current = measureAndMove;

  // Step transition effect: snaps on first visible mount, glides full 240ms on step switches.
  useLayoutEffect(() => {
    measureAndMoveRef.current(activeStep, false);
  }, [containerRef, indicatorRef, activeStep]);

  // Mount-only resize observer: never re-instantiated on activeStep changes so
  // the initial RO callback cannot abort an in-flight stepper glide.
  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;

    const onResize = () => {
      const rect = container.getBoundingClientRect();
      const nextSize = { width: rect.width, height: rect.height };
      const shouldSnap = shouldSnapStepperOnResize(
        lastSizeRef.current,
        nextSize,
        positionedRef.current,
      );
      if (nextSize.width > 0 && nextSize.height > 0) {
        lastSizeRef.current = nextSize;
      }
      if (shouldSnap) {
        measureAndMoveRef.current(activeStepRef.current, true);
      }
    };

    let observer: ResizeObserver | null = null;
    if (typeof ResizeObserver !== "undefined") {
      observer = new ResizeObserver(onResize);
      observer.observe(container);
    }
    window.addEventListener("resize", onResize);

    return () => {
      observer?.disconnect();
      window.removeEventListener("resize", onResize);
      if (indicatorRef.current) {
        gsap.killTweensOf(indicatorRef.current);
      }
    };
  }, [containerRef, indicatorRef]);
}

/* =========================================================================
   3. GateAuditStrip 4-Dot Precision Lock-In (~110ms)
   ========================================================================= */

/**
 * Plays a crisp ~110ms staggered lock-in across the 4 GateAuditStrip indicators
 * when a generation task reaches terminal status (passed / failed).
 * Skipped under prefers-reduced-motion. Returns a cleanup function.
 */
export function animateGateAuditDots(container: HTMLElement | null): () => void {
  if (!container || prefersReducedMotion()) {
    return () => undefined;
  }

  const pills = Array.from(container.querySelectorAll<HTMLElement>(".gate-pill"));
  if (!pills.length) return () => undefined;

  const ctx = gsap.context(() => {
    const tl = gsap.timeline();

    pills.forEach((pill, index) => {
      const dot = pill.querySelector<HTMLElement>(".gate-dot");
      const ring = pill.querySelector<HTMLElement>(".gate-dot-ring");
      const offset = index * GATE_AUDIT_TIMINGS.staggerStep;

      if (dot) {
        tl.fromTo(
          dot,
          { scale: 0.65, opacity: 0.35 },
          {
            scale: 1,
            opacity: 1,
            duration: GATE_AUDIT_TIMINGS.dotDuration,
            ease: "power3.out",
            clearProps: "transform,opacity",
          },
          offset,
        );
      }

      const isActiveTone =
        dot?.classList.contains("is-ok") ||
        dot?.classList.contains("is-fail") ||
        dot?.classList.contains("is-warn");

      if (ring && isActiveTone) {
        tl.fromTo(
          ring,
          { scale: 0.55, opacity: 0.78 },
          {
            scale: 1.4,
            opacity: 0,
            duration: GATE_AUDIT_TIMINGS.ringDuration,
            ease: "power2.out",
            clearProps: "transform,opacity",
          },
          offset,
        );
      }

      if (dot?.classList.contains("is-fail")) {
        tl.fromTo(
          pill,
          { x: GATE_AUDIT_TIMINGS.failNudgeX },
          {
            x: 0,
            duration: GATE_AUDIT_TIMINGS.failNudgeDuration,
            ease: "power2.out",
            clearProps: "transform",
          },
          offset,
        );
      }
    });
  }, container);

  return () => {
    ctx.revert();
  };
}

/* =========================================================================
   4. Interruptible History Detail Drawer (220ms In / 160ms Out)
   ========================================================================= */

export interface UseInterruptibleDrawerOptions {
  open: boolean;
  backdropRef: RefObject<HTMLElement | null>;
  panelRef: RefObject<HTMLElement | null>;
  enterDuration?: number;
  exitDuration?: number;
  offsetX?: number;
}

export interface UseInterruptibleDrawerResult {
  mounted: boolean;
}

/**
 * Keeps the drawer mounted during exit and drives enter (220ms) / exit (160ms)
 * via GSAP with overwrite: "auto" so rapid close/reopen reverses smoothly from
 * live opacity and transform without jump or flicker.
 */
export function useInterruptibleDrawer({
  open,
  backdropRef,
  panelRef,
  enterDuration = DRAWER_TIMINGS.enterDuration,
  exitDuration = DRAWER_TIMINGS.exitDuration,
  offsetX = DRAWER_TIMINGS.offsetX,
}: UseInterruptibleDrawerOptions): UseInterruptibleDrawerResult {
  const [mounted, setMounted] = useState(open);
  const openRef = useRef(open);
  openRef.current = open;
  const initializedDomRef = useRef(false);
  const isMounted = mounted || open;

  useLayoutEffect(() => {
    if (!isMounted) {
      initializedDomRef.current = false;
      return;
    }

    if (open && !mounted) {
      setMounted(true);
    }

    const backdrop = backdropRef.current;
    const panel = panelRef.current;
    if (!backdrop || !panel) return;

    const reduced = prefersReducedMotion();

    // Only set initial off-screen/transparent pose on a fresh mount;
    // mid-flight reversals start seamlessly from the live rendered values!
    if (!initializedDomRef.current) {
      initializedDomRef.current = true;
      gsap.set(backdrop, { opacity: 0 });
      gsap.set(panel, { opacity: 0, x: reduced ? 0 : offsetX });
    }

    if (open) {
      const dur = reduced
        ? DRAWER_TIMINGS.reducedEnterDuration
        : enterDuration;
      gsap.to(backdrop, {
        opacity: 1,
        duration: dur,
        ease: "power2.out",
        overwrite: "auto",
      });
      gsap.to(panel, {
        x: 0,
        opacity: 1,
        duration: dur,
        ease: DRAWER_TIMINGS.enterEase,
        overwrite: "auto",
      });
    } else {
      const dur = reduced ? DRAWER_TIMINGS.reducedExitDuration : exitDuration;
      gsap.to(backdrop, {
        opacity: 0,
        duration: dur,
        ease: "power2.out",
        overwrite: "auto",
      });
      gsap.to(panel, {
        x: reduced ? 0 : offsetX,
        opacity: 0,
        duration: dur,
        ease: DRAWER_TIMINGS.exitEase,
        overwrite: "auto",
        onComplete: () => {
          if (!openRef.current) {
            initializedDomRef.current = false;
            setMounted(false);
          }
        },
      });
    }
  }, [open, mounted, isMounted, backdropRef, panelRef, enterDuration, exitDuration, offsetX]);

  useEffect(
    () => () => {
      if (backdropRef.current) gsap.killTweensOf(backdropRef.current);
      if (panelRef.current) gsap.killTweensOf(panelRef.current);
    },
    [backdropRef, panelRef],
  );

  return { mounted: isMounted };
}
