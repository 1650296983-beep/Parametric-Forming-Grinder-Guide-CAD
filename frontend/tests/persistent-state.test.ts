import test from "node:test";
import assert from "node:assert/strict";
import {
  mergePersistedValue,
  readStored,
  readStoredString,
  removeStored,
  writeStored,
  writeStoredString,
} from "../src/usePersistentState.ts";

test("mergePersistedValue fills missing schema keys and guards corrupt types", () => {
  const defaults = {
    machine_type: "triple_single_down_up",
    wheel_radius: 80,
    large_tile_clearance: false,
    wheel_sequence: ["下", "上"],
    nested: { a: 1, b: "ok" },
  };

  const merged = mergePersistedValue(
    {
      machine_type: "bed_618",
      wheel_radius: "not-a-number",
      nested: { a: 2 },
    },
    defaults,
  );

  assert.deepEqual(merged, {
    machine_type: "bed_618",
    wheel_radius: 80,
    large_tile_clearance: false,
    wheel_sequence: ["下", "上"],
    nested: { a: 2, b: "ok" },
  });

  assert.deepEqual(mergePersistedValue(null, defaults), defaults);
  assert.deepEqual(mergePersistedValue("corrupt", defaults), defaults);
  assert.equal(mergePersistedValue(Number.NaN, 80), 80);
  assert.equal(mergePersistedValue(42, "system"), "system");
  assert.equal(mergePersistedValue("dark", "system"), "dark");
});

test("storage helpers round-trip and merge persisted objects cleanly", () => {
  const backing = new Map<string, string>();
  const originalWindow = globalThis.window;

  try {
    (globalThis as unknown as { window: unknown }).window = {
      localStorage: {
        getItem: (key: string) => backing.get(key) ?? null,
        setItem: (key: string, val: string) => {
          backing.set(key, val);
        },
        removeItem: (key: string) => {
          backing.delete(key);
        },
      },
    };

    writeStoredString("canvas-theme", "light");
    assert.equal(readStoredString("canvas-theme"), "light");

    writeStored("draft", { finished_spec: "R9.6*42.6*8.6*2.1" });
    const restored = readStored("draft", {
      finished_spec: "",
      wheel_radius: 80,
      large_tile_clearance: false,
    });
    assert.deepEqual(restored, {
      finished_spec: "R9.6*42.6*8.6*2.1",
      wheel_radius: 80,
      large_tile_clearance: false,
    });

    removeStored("draft");
    assert.deepEqual(
      readStored("draft", { finished_spec: "", wheel_radius: 80 }),
      { finished_spec: "", wheel_radius: 80 },
    );
  } finally {
    (globalThis as unknown as { window: unknown }).window = originalWindow;
  }
});
