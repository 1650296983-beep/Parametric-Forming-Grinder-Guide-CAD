export function resolveSvgCssVars(
  svgMarkup: string,
  tokens: ReadonlyMap<string, string>,
  fallbackColor = "#e8f1f8",
): string {
  return svgMarkup.replace(
    /var\((--[a-z0-9-]+)(?:\s*,\s*([^)]+))?\)/gi,
    (_match, name: string, fallback?: string) =>
      tokens.get(name) ?? fallback?.trim() ?? fallbackColor,
  );
}

export function buildSvgDataUri(svgMarkup: string): string {
  return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svgMarkup)}`;
}

export interface LoadImageLike {
  onload: ((...args: never[]) => unknown) | null;
  onerror: ((...args: never[]) => unknown) | null;
  src: string;
}

export function loadSvgImageFromDataUri<
  T extends LoadImageLike = HTMLImageElement,
>(
  svgMarkup: string,
  createImage?: () => T,
): Promise<T> {
  const dataUri = buildSvgDataUri(svgMarkup);
  return new Promise<T>((resolve, reject) => {
    const img = createImage
      ? createImage()
      : (new Image() as unknown as T);
    img.onload = () => resolve(img);
    img.onerror = () => reject(new Error("SVG 渲染失败"));
    img.src = dataUri;
  });
}

export type PngDeliveryMethod =
  | "clipboard"
  | "saved"
  | "downloaded"
  | "cancelled";

export interface DeliverPngOptions {
  pngBlob: Blob;
  filename: string;
  getPngDataUrl?: () => string;
  clipboardWrite?: (blob: Blob) => Promise<void>;
  nativeSave?: (filename: string, bytes: Uint8Array) => Promise<boolean>;
  triggerDownload?: (href: string, filename: string) => void;
}

export async function deliverPngExport(
  options: DeliverPngOptions,
): Promise<PngDeliveryMethod> {
  const {
    pngBlob,
    filename,
    getPngDataUrl,
    clipboardWrite,
    nativeSave,
    triggerDownload,
  } = options;

  const writeToClipboard =
    clipboardWrite ??
    (typeof navigator !== "undefined" &&
    typeof navigator.clipboard?.write === "function" &&
    typeof ClipboardItem !== "undefined"
      ? async (blob: Blob) => {
          await navigator.clipboard.write([
            new ClipboardItem({ "image/png": blob }),
          ]);
        }
      : undefined);

  if (writeToClipboard) {
    try {
      await writeToClipboard(pngBlob);
      return "clipboard";
    } catch {
      // Fall through to native save dialog or browser download.
    }
  }

  if (nativeSave) {
    try {
      const bytes = new Uint8Array(await pngBlob.arrayBuffer());
      const saved = await nativeSave(filename, bytes);
      return saved ? "saved" : "cancelled";
    } catch {
      // Fall through to browser download.
    }
  }

  let href: string | null = null;
  let revokeObjectUrl: string | null = null;
  if (getPngDataUrl) {
    try {
      const dataUrl = getPngDataUrl();
      if (dataUrl.startsWith("data:image/png")) {
        href = dataUrl;
      }
    } catch {
      href = null;
    }
  }
  if (
    !href &&
    typeof URL !== "undefined" &&
    typeof URL.createObjectURL === "function"
  ) {
    revokeObjectUrl = URL.createObjectURL(pngBlob);
    href = revokeObjectUrl;
  }
  if (!href) {
    throw new Error("PNG 下载不可用");
  }

  const download =
    triggerDownload ??
    ((downloadHref: string, downloadName: string) => {
      const anchor = document.createElement("a");
      anchor.href = downloadHref;
      anchor.download = downloadName;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
    });

  download(href, filename);
  if (revokeObjectUrl) {
    const toRevoke = revokeObjectUrl;
    setTimeout(() => URL.revokeObjectURL(toRevoke), 1000);
  }
  return "downloaded";
}
