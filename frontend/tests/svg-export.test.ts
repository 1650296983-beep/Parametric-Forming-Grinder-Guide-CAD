import test from "node:test";
import assert from "node:assert/strict";
import {
  buildSvgDataUri,
  deliverPngExport,
  loadSvgImageFromDataUri,
  resolveSvgCssVars,
  type LoadImageLike,
} from "../src/svgExport.ts";

test("resolveSvgCssVars substitutes CSS tokens and preserves fallback colors", () => {
  const tokens = new Map<string, string>([
    ["--cad-bg", "#0f1c26"],
    ["--cad-dimensions", "#64cce0"],
  ]);
  const svg =
    '<svg><rect fill="var(--cad-bg)"/><text fill="var(--cad-dimensions)" stroke="var(--unknown, #ffffff)"/></svg>';
  const resolved = resolveSvgCssVars(svg, tokens);
  assert.equal(
    resolved,
    '<svg><rect fill="#0f1c26"/><text fill="#64cce0" stroke="#ffffff"/></svg>',
  );
});

test("buildSvgDataUri generates CSP-safe UTF-8 data URI with zero blob: dependency", () => {
  const markup =
    '<svg xmlns="http://www.w3.org/2000/svg"><text>导轨截面 R27.03</text></svg>';
  const uri = buildSvgDataUri(markup);
  assert.ok(uri.startsWith("data:image/svg+xml;charset=utf-8,"));
  assert.ok(!uri.startsWith("blob:"));
  const decoded = decodeURIComponent(
    uri.slice("data:image/svg+xml;charset=utf-8,".length),
  );
  assert.equal(decoded, markup);
});

test("loadSvgImageFromDataUri loads via data:image/svg+xml without calling URL.createObjectURL", async () => {
  const originalCreateObjectURL = URL.createObjectURL;
  let createObjectUrlCalls = 0;
  URL.createObjectURL = () => {
    createObjectUrlCalls += 1;
    return "blob:should-not-be-called";
  };

  try {
    let assignedSrc = "";
    const loaded = await loadSvgImageFromDataUri<LoadImageLike>(
      '<svg xmlns="http://www.w3.org/2000/svg"><line x1="0" y1="0" x2="10" y2="10"/></svg>',
      () => {
        const fake: LoadImageLike = {
          onload: null,
          onerror: null,
          get src() {
            return assignedSrc;
          },
          set src(value: string) {
            assignedSrc = value;
            queueMicrotask(() => fake.onload?.());
          },
        };
        return fake;
      },
    );
    assert.ok(loaded);
    assert.ok(assignedSrc.startsWith("data:image/svg+xml;charset=utf-8,"));
    assert.equal(createObjectUrlCalls, 0);

    await assert.rejects(
      () =>
        loadSvgImageFromDataUri<LoadImageLike>("<svg/>", () => {
          const fake: LoadImageLike = {
            onload: null,
            onerror: null,
            get src() {
              return "";
            },
            set src(_value: string) {
              queueMicrotask(() => fake.onerror?.());
            },
          };
          return fake;
        }),
      /SVG 渲染失败/,
    );
  } finally {
    URL.createObjectURL = originalCreateObjectURL;
  }
});

test("deliverPngExport prefers clipboard, falls back to native save or data-URI download", async () => {
  const pngBlob = new Blob([new Uint8Array([137, 80, 78, 71])], {
    type: "image/png",
  });

  // 1. Happy path: clipboard write succeeds
  let clipboardBlob: Blob | null = null;
  const clipMethod = await deliverPngExport({
    pngBlob,
    filename: "guide-1-section.png",
    clipboardWrite: async (blob) => {
      clipboardBlob = blob;
    },
  });
  assert.equal(clipMethod, "clipboard");
  assert.equal(clipboardBlob, pngBlob);

  // 2. Clipboard fails -> Tauri nativeSave succeeds
  let savedName = "";
  let savedLen = 0;
  const savedMethod = await deliverPngExport({
    pngBlob,
    filename: "guide-2-section.png",
    clipboardWrite: async () => {
      throw new Error("clipboard unavailable");
    },
    nativeSave: async (name, bytes) => {
      savedName = name;
      savedLen = bytes.byteLength;
      return true;
    },
  });
  assert.equal(savedMethod, "saved");
  assert.equal(savedName, "guide-2-section.png");
  assert.equal(savedLen, 4);

  // 3. Clipboard fails -> user cancels Tauri nativeSave -> returns "cancelled" without browser download
  let unexpectedDownload = false;
  const cancelledMethod = await deliverPngExport({
    pngBlob,
    filename: "guide-3-section.png",
    clipboardWrite: async () => {
      throw new Error("clipboard unavailable");
    },
    nativeSave: async () => false,
    triggerDownload: () => {
      unexpectedDownload = true;
    },
  });
  assert.equal(cancelledMethod, "cancelled");
  assert.equal(unexpectedDownload, false);

  // 4. Browser without clipboard -> clean fallback download using PNG data URI (no blob:)
  let downloadedHref = "";
  let downloadedName = "";
  const downloadMethod = await deliverPngExport({
    pngBlob,
    filename: "guide-4-section.png",
    getPngDataUrl: () => "data:image/png;base64,iVBORw0KGgo=",
    triggerDownload: (href, name) => {
      downloadedHref = href;
      downloadedName = name;
    },
  });
  assert.equal(downloadMethod, "downloaded");
  assert.equal(downloadedHref, "data:image/png;base64,iVBORw0KGgo=");
  assert.equal(downloadedName, "guide-4-section.png");
});
