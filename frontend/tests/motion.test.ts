import test from "node:test";
import assert from "node:assert/strict";
import {
  DRAWER_TIMINGS,
  GATE_AUDIT_TIMINGS,
  POINTER_SPRING_CONFIG,
  SCHEME_A_TIMINGS,
  animateGateAuditDots,
  getDraftingPhaseRank,
  isEligibleSpringButtonElement,
  isSpringPointerEvent,
  mapGenerationStageToDraftingPhase,
  prefersReducedMotion,
  shouldSnapStepperOnResize,
  supportsFinePointer,
} from "../src/motion.ts";

test("media preference guards fail safe in non-DOM environments and honor matchMedia", () => {
  const originalWindow = globalThis.window;
  try {
    (globalThis as unknown as { window: unknown }).window = undefined;
    assert.equal(prefersReducedMotion(), false);
    assert.equal(supportsFinePointer(), false);

    (globalThis as unknown as { window: unknown }).window = {
      matchMedia: (query: string) => ({
        matches:
          query === "(prefers-reduced-motion: reduce)" ||
          query === "(hover: hover) and (pointer: fine)",
      }),
    };
    assert.equal(prefersReducedMotion(), true);
    assert.equal(supportsFinePointer(), true);

    (globalThis as unknown as { window: unknown }).window = {
      matchMedia: (query: string) => ({
        matches: query === "(hover: hover) and (pointer: fine)",
      }),
    };
    assert.equal(prefersReducedMotion(), false);
    assert.equal(supportsFinePointer(), true);
  } finally {
    (globalThis as unknown as { window: unknown }).window = originalWindow;
  }
});

test("pointer spring guard allows primary mouse/pen only and excludes touch/keyboard", () => {
  assert.equal(isSpringPointerEvent({ button: 0, pointerType: "mouse" }), true);
  assert.equal(isSpringPointerEvent({ button: 0, pointerType: "pen" }), true);
  assert.equal(
    isSpringPointerEvent({ button: 0, pointerType: "touch" }),
    false,
  );
  assert.equal(
    isSpringPointerEvent({ button: 2, pointerType: "mouse" }),
    false,
  );
  assert.equal(
    isSpringPointerEvent({ button: 1, pointerType: "mouse" }),
    false,
  );
  assert.equal(isSpringPointerEvent({ button: 0, pointerType: "" }), false);
  assert.equal(isSpringPointerEvent({}), false);
});

test("button eligibility guard skips disabled, aria-disabled, and static buttons", () => {
  const makeBtn = (
    overrides: Partial<{
      disabled: boolean;
      ariaDisabled: string | null;
      classes: string[];
      motionStatic: string | undefined;
    }> = {},
  ) => ({
    disabled: overrides.disabled ?? false,
    getAttribute: (name: string) =>
      name === "aria-disabled" ? (overrides.ariaDisabled ?? null) : null,
    classList: {
      contains: (token: string) => (overrides.classes ?? []).includes(token),
    },
    dataset: {
      motionStatic: overrides.motionStatic,
    },
  });

  assert.equal(isEligibleSpringButtonElement(null), false);
  assert.equal(isEligibleSpringButtonElement(makeBtn()), true);
  assert.equal(isEligibleSpringButtonElement(makeBtn({ disabled: true })), false);
  assert.equal(
    isEligibleSpringButtonElement(makeBtn({ ariaDisabled: "true" })),
    false,
  );
  assert.equal(
    isEligibleSpringButtonElement(makeBtn({ classes: ["button", "is-static"] })),
    false,
  );
  assert.equal(
    isEligibleSpringButtonElement(makeBtn({ motionStatic: "true" })),
    false,
  );
});

test("Scheme A stage mapper tracks real backend stages monotonically and handles idle/fail", () => {
  // Outside active generation -> never drafts
  assert.equal(mapGenerationStageToDraftingPhase(null, false, false), "idle");
  assert.equal(
    mapGenerationStageToDraftingPhase("outline", false, false),
    "idle",
  );
  assert.equal(
    mapGenerationStageToDraftingPhase("complete", false, false),
    "complete",
  );

  // Active generation maps real backend stages accurately
  assert.equal(
    mapGenerationStageToDraftingPhase("queued", true, false),
    "preparing",
  );
  assert.equal(
    mapGenerationStageToDraftingPhase("preparing", true, false),
    "preparing",
  );
  assert.equal(
    mapGenerationStageToDraftingPhase("outline", true, false),
    "outline",
  );
  assert.equal(
    mapGenerationStageToDraftingPhase("cavity", true, false),
    "cavity",
  );
  assert.equal(
    mapGenerationStageToDraftingPhase("dimensions", true, false),
    "dimensions",
  );
  assert.equal(
    mapGenerationStageToDraftingPhase("candidate", true, false),
    "validation",
  );
  assert.equal(
    mapGenerationStageToDraftingPhase("preview", true, false),
    "validation",
  );
  assert.equal(
    mapGenerationStageToDraftingPhase("validation", true, false),
    "validation",
  );
  assert.equal(
    mapGenerationStageToDraftingPhase("promotion", true, false),
    "promotion",
  );
  assert.equal(
    mapGenerationStageToDraftingPhase("dwg_export", true, false),
    "dwg_export",
  );

  // Failure takes immediate precedence
  assert.equal(
    mapGenerationStageToDraftingPhase("validation", false, true),
    "failed",
  );
  assert.equal(
    mapGenerationStageToDraftingPhase("dwg_export", true, true),
    "failed",
  );

  // Ranks increase monotonically through the real workflow
  const ordered = [
    "idle",
    "preparing",
    "outline",
    "cavity",
    "dimensions",
    "validation",
    "promotion",
    "dwg_export",
    "complete",
    "failed",
  ] as const;
  for (let i = 1; i < ordered.length; i += 1) {
    assert.ok(
      getDraftingPhaseRank(ordered[i]) > getDraftingPhaseRank(ordered[i - 1]),
      `expected ${ordered[i]} rank > ${ordered[i - 1]} rank`,
    );
  }
});

test("motion timing budgets satisfy approved CAD Motion Lab & U02-04 constraints", () => {
  assert.ok(
    SCHEME_A_TIMINGS.convergeDuration <= 0.12,
    "immediate convergence must settle within <= 120ms",
  );
  assert.ok(
    SCHEME_A_TIMINGS.reducedConvergeDuration <= 0.12,
    "reduced-motion convergence must settle within <= 120ms",
  );
  assert.equal(DRAWER_TIMINGS.enterDuration, 0.22);
  assert.equal(DRAWER_TIMINGS.exitDuration, 0.16);

  const fourDotSpanMs =
    (3 * GATE_AUDIT_TIMINGS.staggerStep + GATE_AUDIT_TIMINGS.ringDuration) *
    1000;
  assert.ok(
    fourDotSpanMs <= GATE_AUDIT_TIMINGS.totalBudgetMs,
    `4-dot lock-in (${fourDotSpanMs.toFixed(1)}ms) must fit within ${GATE_AUDIT_TIMINGS.totalBudgetMs}ms`,
  );

  assert.ok(
    POINTER_SPRING_CONFIG.pressScale > 0.94 &&
      POINTER_SPRING_CONFIG.pressScale < 1,
  );
  assert.ok(POINTER_SPRING_CONFIG.releaseCommitEase.startsWith("back.out("));
});

test("animateGateAuditDots safely no-ops for null container or reduced motion", () => {
  assert.doesNotThrow(() => {
    const cleanup = animateGateAuditDots(null);
    cleanup();
  });

  const originalWindow = globalThis.window;
  try {
    (globalThis as unknown as { window: unknown }).window = {
      matchMedia: (query: string) => ({
        matches: query === "(prefers-reduced-motion: reduce)",
      }),
    };
    let queried = false;
    const fakeContainer = {
      querySelectorAll: () => {
        queried = true;
        return [];
      },
    } as unknown as HTMLElement;
    const cleanup = animateGateAuditDots(fakeContainer);
    cleanup();
    assert.equal(queried, false);
  } finally {
    (globalThis as unknown as { window: unknown }).window = originalWindow;
  }
});

test("shouldSnapStepperOnResize ignores initial/same-size callbacks and snaps on real resize or first reveal", () => {
  // Hidden container (e.g. display:none tab switch) never snaps
  assert.equal(
    shouldSnapStepperOnResize(
      { width: 1200, height: 56 },
      { width: 0, height: 0 },
      true,
    ),
    false,
  );

  // First reveal after hidden mount snaps into place without load jump
  assert.equal(
    shouldSnapStepperOnResize(null, { width: 1200, height: 56 }, false),
    true,
  );

  // Already positioned with identical size (initial ResizeObserver delivery) must NOT kill glide
  assert.equal(
    shouldSnapStepperOnResize(
      { width: 1200, height: 56 },
      { width: 1200, height: 56 },
      true,
    ),
    false,
  );
  assert.equal(
    shouldSnapStepperOnResize(
      { width: 1200, height: 56 },
      { width: 1200.2, height: 56.1 },
      true,
    ),
    false,
  );
  assert.equal(
    shouldSnapStepperOnResize(null, { width: 1200, height: 56 }, true),
    false,
  );

  // Genuine width or height change snaps cleanly to prevent drift
  assert.equal(
    shouldSnapStepperOnResize(
      { width: 1200, height: 56 },
      { width: 960, height: 56 },
      true,
    ),
    true,
  );
  assert.equal(
    shouldSnapStepperOnResize(
      { width: 1200, height: 56 },
      { width: 1200, height: 64 },
      true,
    ),
    true,
  );
});
