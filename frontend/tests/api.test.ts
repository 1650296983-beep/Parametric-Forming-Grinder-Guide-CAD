import test from "node:test";
import assert from "node:assert/strict";
import {
  ApiHttpError,
  api,
  canonicalDesignPayload,
  createLatestRequestGuard,
  formatApiErrorDetail,
  resetApiBaseUrl,
} from "../src/api.ts";
import type { DesignInput } from "../src/types.ts";

const sampleDesign: DesignInput = {
  machine_type: "triple_single_down_up",
  guide_rail_type: "single_guide",
  wheel_sequence: ["下", "上"],
  first_wheel_side: "lower",
  template_coordinate_system: "section_xy_y_up",
  finished_spec: "R9.6*42.6*8.6*2.1",
  pre_grinding_spec: "42.6*8.6(±0.01)*2.1(+-0.02)",
  product_shape_after: "bread_shape",
  product_shape_before: "rectangular_block",
  tolerance: { width_upper: 0.01 },
  relief: "4-1",
  single_side_or_high_requirement: false,
  high_symmetry_requirement: false,
  large_tile_clearance: false,
  wheel_radius: 80,
};

test("formatApiErrorDetail formats FastAPI 422 arrays without [object Object]", () => {
  const detail = [
    {
      loc: ["body", "design", "wheel_radius"],
      msg: "Input should be greater than 0",
      type: "greater_than",
    },
    {
      loc: ["body", "pre_grinding_spec"],
      msg: "Field required",
      type: "missing",
    },
  ];
  const formatted = formatApiErrorDetail(detail, 422);
  assert.equal(formatted, "砂轮半径：必须大于 0；成型磨前规格：为必填项");
  assert.ok(!formatted.includes("[object Object]"));

  assert.equal(formatApiErrorDetail("槽宽超限", 422), "槽宽超限");
  assert.equal(formatApiErrorDetail({ message: "模板未找到" }, 404), "模板未找到");
  assert.match(formatApiErrorDetail([], 422), /校验失败/);
  assert.match(formatApiErrorDetail(null, 503), /繁忙/);
});

test("canonicalDesignPayload strips legacy tolerance, normalizes fullwidth specs/relief, and expands symmetric tolerances", () => {
  const payload = canonicalDesignPayload(sampleDesign);
  assert.equal("tolerance" in payload, false);
  assert.equal(
    payload.pre_grinding_spec,
    "42.6*8.6(+0.01/-0.01)*2.1(+0.02/-0.02)",
  );
  assert.equal(payload.finished_spec, "R9.6*42.6*8.6*2.1");
  assert.equal(payload.relief, "4-1");

  // Unblurred full-width / pasted CAD symbols (Cmd+Enter path) must normalize cleanly before hitting FastAPI
  const fullwidthPayload = canonicalDesignPayload({
    ...sampleDesign,
    finished_spec: " Ｒ２７.０３＊ｒ２３.５３×５.２４ｘ４０＊３.５ ",
    pre_grinding_spec: " ４０＊５.２４（±０.０１）＊３.６５（＋／－０.０２） ",
    relief: " ４－０.６ ",
  });
  assert.equal(fullwidthPayload.finished_spec, "R27.03*R23.53*5.24*40*3.5");
  assert.equal(
    fullwidthPayload.pre_grinding_spec,
    "40*5.24(+0.01/-0.01)*3.65(+0.02/-0.02)",
  );
  assert.equal(fullwidthPayload.relief, "4-0.6");
});

test("createLatestRequestGuard aborts superseded requests", () => {
  const guard = createLatestRequestGuard();
  const first = guard.next();
  assert.equal(first.isCurrent(), true);
  assert.equal(first.signal.aborted, false);

  const second = guard.next();
  assert.equal(first.signal.aborted, true);
  assert.equal(first.isCurrent(), false);
  assert.equal(second.signal.aborted, false);
  assert.equal(second.isCurrent(), true);

  guard.invalidate();
  assert.equal(second.signal.aborted, true);
  assert.equal(second.isCurrent(), false);
});

test("api.validate supports includeScene option and throws ApiHttpError on 422", async () => {
  const originalFetch = globalThis.fetch;
  const requests: Array<{ url: string; body: string | undefined }> = [];
  resetApiBaseUrl();

  try {
    globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
      requests.push({
        url: String(input),
        body: typeof init?.body === "string" ? init.body : undefined,
      });
      if (String(input).includes("include_scene=false")) {
        return new Response(
          JSON.stringify({ scene: null, message: "ok" }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(
        JSON.stringify({
          detail: [
            {
              loc: ["body", "finished_spec"],
              msg: "Value error, 规格无效",
              type: "value_error",
            },
          ],
        }),
        { status: 422, headers: { "Content-Type": "application/json" } },
      );
    }) as typeof fetch;

    const okResult = await api.validate(sampleDesign, { includeScene: false });
    assert.equal(okResult.scene, null);
    assert.equal(requests[0].url, "/api/designs/validate?include_scene=false");
    assert.match(requests[0].body ?? "", /\+0\.01\/-0\.01/);

    await assert.rejects(
      () => api.validate(sampleDesign),
      (err: unknown) => {
        assert.ok(err instanceof ApiHttpError);
        assert.equal(err.status, 422);
        assert.equal(err.message, "成品规格：规格无效");
        return true;
      },
    );
  } finally {
    globalThis.fetch = originalFetch;
    resetApiBaseUrl();
  }
});

test("api.cancelTask posts to task cancel endpoint", async () => {
  const originalFetch = globalThis.fetch;
  let calledUrl = "";
  let calledMethod = "";
  resetApiBaseUrl();

  try {
    globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
      calledUrl = String(input);
      calledMethod = init?.method ?? "GET";
      return new Response(
        JSON.stringify({ task_id: "task/1", status: "cancelled", cancelled: true }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }) as typeof fetch;

    const res = await api.cancelTask("task/1");
    assert.equal(calledUrl, "/api/tasks/task%2F1/cancel");
    assert.equal(calledMethod, "POST");
    assert.equal(res.cancelled, true);
  } finally {
    globalThis.fetch = originalFetch;
    resetApiBaseUrl();
  }
});

test("Tauri cold-start rejection does not poison apiBaseUrl cache", async () => {
  const originalWindow = globalThis.window;
  const originalFetch = globalThis.fetch;
  let engineCalls = 0;
  resetApiBaseUrl();

  try {
    (globalThis as unknown as { window: unknown }).window = {
      __TAURI_INTERNALS__: {
        invoke: async (cmd: string) => {
          assert.equal(cmd, "engine_status");
          engineCalls += 1;
          if (engineCalls === 1) {
            return { running: false, apiBaseUrl: null, error: "正在启动侧车" };
          }
          if (engineCalls === 2) {
            throw new Error("IPC timeout");
          }
          return {
            running: true,
            apiBaseUrl: "http://127.0.0.1:43210",
            error: null,
          };
        },
      },
    };
    globalThis.fetch = (async (input: RequestInfo | URL) => {
      assert.equal(String(input), "http://127.0.0.1:43210/api/health");
      return new Response(JSON.stringify({ status: "ok" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }) as typeof fetch;

    await assert.rejects(() => api.health(), /正在启动侧车/);
    await assert.rejects(() => api.health(), /IPC timeout/);
    const ok = await api.health();
    assert.deepEqual(ok, { status: "ok" });
    assert.equal(engineCalls, 3);
  } finally {
    (globalThis as unknown as { window: unknown }).window = originalWindow;
    globalThis.fetch = originalFetch;
    resetApiBaseUrl();
  }
});

test("api.updateSettings supports partial storage_mode updates and api.cleanupStorage posts cleanly", async () => {
  const originalFetch = globalThis.fetch;
  const calls: Array<{ url: string; method: string; body: string | undefined }> = [];
  resetApiBaseUrl();

  try {
    globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
      calls.push({
        url: String(input),
        method: init?.method ?? "GET",
        body: typeof init?.body === "string" ? init.body : undefined,
      });
      if (String(input) === "/api/settings") {
        return new Response(
          JSON.stringify({
            autocad_core_console: "/opt/AcCoreConsole",
            app_data_root: "/tmp/data",
            storage_mode: "compact",
            storage_stats: {
              storage_mode: "compact",
              task_count: 2,
              total_bytes: 2048,
              dxf_bytes: 1024,
              dwg_bytes: 512,
              other_bytes: 512,
              reclaimable_bytes: 1024,
              reclaimable_file_count: 1,
            },
            autocad: {
              available: true,
              path: "/opt/AcCoreConsole",
              version: "2024",
              source: "configured",
              detected: [],
            },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(
        JSON.stringify({
          tasks_scanned: 2,
          tasks_compacted: 1,
          files_removed: 1,
          bytes_freed: 1024,
          storage_stats: {
            storage_mode: "compact",
            task_count: 2,
            total_bytes: 1024,
            dxf_bytes: 0,
            dwg_bytes: 512,
            other_bytes: 512,
            reclaimable_bytes: 0,
            reclaimable_file_count: 0,
          },
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }) as typeof fetch;

    const updated = await api.updateSettings({ storage_mode: "compact" });
    assert.equal(updated.storage_mode, "compact");
    assert.equal(calls[0].url, "/api/settings");
    assert.equal(calls[0].method, "PUT");
    assert.deepEqual(JSON.parse(calls[0].body ?? "{}"), {
      storage_mode: "compact",
    });

    const cleaned = await api.cleanupStorage();
    assert.equal(cleaned.bytes_freed, 1024);
    assert.equal(cleaned.storage_stats.reclaimable_bytes, 0);
    assert.equal(calls[1].url, "/api/settings/cleanup-storage");
    assert.equal(calls[1].method, "POST");
  } finally {
    globalThis.fetch = originalFetch;
    resetApiBaseUrl();
  }
});
