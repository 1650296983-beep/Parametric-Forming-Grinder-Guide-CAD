export type SpecKind = "finished" | "preform";
export type SpecShape =
  | "bread_shape"
  | "tile_shape"
  | "rectangular_block"
  | "same_r_tile";
export type ProductShape = SpecShape;

export interface ParsedTolerance {
  upper: number;
  lower: number;
  symmetric: boolean;
  formatted: string;
  canonical: string;
}

export interface SpecToken {
  label: string;
  raw: string;
  value: number | null;
  tolerance: string | null;
  toleranceBounds?: { upper: number; lower: number } | null;
  radius: boolean;
}

export interface SpecPreview {
  normalized: string;
  tokens: SpecToken[];
  error: string | null;
  errors: string[];
  warning: string | null;
  warnings: string[];
  suggestedShape?: ProductShape;
  suggestedShapeLabel?: string;
}

const SHAPE_LABELS: Record<SpecShape, string> = {
  bread_shape: "馒头型（单 R）",
  tile_shape: "瓦型（双 R）",
  rectangular_block: "方块",
  same_r_tile: "同 R 瓦型",
};

const LABELS: Record<string, string[]> = {
  "finished:bread_shape": ["R", "长度", "宽度", "厚度"],
  "finished:tile_shape": ["R 外", "R 内", "弦宽", "长度", "厚度"],
  "preform:rectangular_block": ["长度", "宽度", "厚度"],
  "preform:same_r_tile": ["R", "R", "弦宽", "长度", "厚度"],
};

const EXAMPLES: Record<string, string> = {
  "finished:bread_shape": "R9.6*42.6*8.6*2.1",
  "finished:tile_shape": "R30*R28*8.6*42.6*2.0",
  "preform:rectangular_block": "42.6*8.6(-0.07/-0.09)*2.1(+0.01/-0.01)",
  "preform:same_r_tile": "R30*R30*8.6(-0.07/-0.09)*42.6*2.1(+0.01/-0.01)",
};

const HINTS: Record<string, string> = {
  "finished:bread_shape": "R * 长度 * 宽度 * 厚度",
  "finished:tile_shape": "R 外 * R 内 * 弦宽 * 长度 * 厚度",
  "preform:rectangular_block": "长度 * 宽度(上公差/下公差) * 厚度(上公差/下公差)",
  "preform:same_r_tile":
    "R * R * 弦宽(上公差/下公差) * 长度 * 厚度(上公差/下公差)",
};

const REQUIRED_TOLERANCE_INDEX: Record<string, number> = {
  "preform:rectangular_block": 1,
  "preform:same_r_tile": 2,
};

const ALLOWED_TOLERANCE_INDICES: Record<string, ReadonlySet<number>> = {
  "finished:bread_shape": new Set<number>(),
  "finished:tile_shape": new Set<number>([2, 4]),
  "preform:rectangular_block": new Set<number>([0, 1, 2]),
  "preform:same_r_tile": new Set<number>([2, 4]),
};

const FULLWIDTH_FROM = 0xff01;
const FULLWIDTH_TO = 0xff5e;
const ASCII_OFFSET = 0xfee0;

const DASHES = /[−–—―﹣－]/g;
const MULTIPLY = /[×✕✖✱∗＊]/g;
const SPACES = /[\s 　]+/g;

const key = (kind: SpecKind, shape: SpecShape) => `${kind}:${shape}`;

export function shapeLabel(shape: SpecShape): string {
  return SHAPE_LABELS[shape] ?? shape;
}

export function normalizeSpec(input: string): string {
  let value = "";
  for (const character of input) {
    const code = character.codePointAt(0) ?? 0;
    if (code >= FULLWIDTH_FROM && code <= FULLWIDTH_TO) {
      value += String.fromCodePoint(code - ASCII_OFFSET);
    } else {
      value += character;
    }
  }
  return value
    .replace(DASHES, "-")
    .replace(MULTIPLY, "*")
    .replace(/[xX]/g, "*")
    .replace(/[rｒ]/g, "R")
    .replace(SPACES, "")
    .replace(/\((?:\+\/?-|-\+)(\d+(?:\.\d+)?)\)/g, "(±$1)")
    .replace(/±/g, "±");
}

/**
 * Expand symmetric tolerance shorthand `(±t)` / `(+-t)` / `(+/-t)` into explicit `(+t/-t)`
 * so backend parsers and filename formatters receive canonical upper/lower pairs.
 */
export function expandSymmetricTolerances(input: string): string {
  return normalizeSpec(input).replace(
    /\((?:±|\+\/?-|-\+)(\d+(?:\.\d+)?)\)/g,
    "(+$1/-$1)",
  );
}

export function expectedTokenLabels(
  kind: SpecKind,
  shape: SpecShape,
): string[] {
  return LABELS[key(kind, shape)] ?? [];
}

export function specHint(kind: SpecKind, shape: SpecShape): string {
  return HINTS[key(kind, shape)] ?? "";
}

export function exampleSpec(
  kind: SpecKind,
  shape: SpecShape,
  _pairedShape?: SpecShape,
): string {
  return EXAMPLES[key(kind, shape)] ?? "";
}

export function splitTopLevel(value: string): string[] {
  const parts: string[] = [];
  let depth = 0;
  let current = "";
  for (const character of value) {
    if (character === "(") depth += 1;
    if (character === ")") depth -= 1;
    if (character === "*" && depth === 0) {
      parts.push(current);
      current = "";
    } else {
      current += character;
    }
  }
  parts.push(current);
  return parts;
}

export function parseTolerance(raw: string): ParsedTolerance | null {
  const compact = normalizeSpec(raw);
  if (!compact) return null;

  const symmetricMatch = compact.match(/^(?:±|\+\/?-|-\+)(\d+(?:\.\d+)?)$/);
  if (symmetricMatch) {
    const magnitude = Number(symmetricMatch[1]);
    if (!Number.isFinite(magnitude)) return null;
    const rawMag = symmetricMatch[1];
    return {
      upper: magnitude,
      lower: magnitude === 0 ? 0 : -magnitude,
      symmetric: true,
      formatted: `±${rawMag}`,
      canonical: `+${rawMag}/-${rawMag}`,
    };
  }

  const pairMatch = compact.match(
    /^([+-]?\d+(?:\.\d+)?)\/([+-]?\d+(?:\.\d+)?)$/,
  );
  if (!pairMatch) return null;
  const upper = Number(pairMatch[1]);
  const lower = Number(pairMatch[2]);
  if (!Number.isFinite(upper) || !Number.isFinite(lower)) return null;
  return {
    upper,
    lower,
    symmetric: false,
    formatted: `${pairMatch[1]} / ${pairMatch[2]}`,
    canonical: `${pairMatch[1]}/${pairMatch[2]}`,
  };
}

export function validateToleranceBounds(
  nominal: number,
  tolerance: Pick<ParsedTolerance, "upper" | "lower">,
  label: string,
): string | null {
  if (tolerance.upper < tolerance.lower) {
    return `${label}的上公差（${tolerance.upper}）不能小于下公差（${tolerance.lower}）。`;
  }
  if (Number.isFinite(nominal) && nominal > 0 && nominal + tolerance.lower <= 0) {
    return `${label}的下限尺寸必须大于 0。`;
  }
  return null;
}

function detectSuggestedShape(
  kind: SpecKind,
  shape: SpecShape,
  parts: string[],
): { shape: ProductShape; error: string } | null {
  if (
    kind === "finished" &&
    shape === "bread_shape" &&
    parts.length === 5 &&
    parts.slice(0, 2).every((part) => /^R\d/i.test(part))
  ) {
    return {
      shape: "tile_shape",
      error: "双 R 规格请选择“瓦型（双 R）”。",
    };
  }
  if (
    kind === "finished" &&
    shape === "tile_shape" &&
    parts.length === 4 &&
    /^R\d/i.test(parts[0] ?? "") &&
    !/^R\d/i.test(parts[1] ?? "")
  ) {
    return {
      shape: "bread_shape",
      error: "单 R 四段规格请选择“馒头型（单 R）”。",
    };
  }
  if (
    kind === "preform" &&
    shape === "rectangular_block" &&
    parts.length === 5 &&
    parts.slice(0, 2).every((part) => /^R\d/i.test(part))
  ) {
    return {
      shape: "same_r_tile",
      error: "双 R 磨前规格请选择“同 R 瓦型”。",
    };
  }
  if (
    kind === "preform" &&
    shape === "same_r_tile" &&
    parts.length === 3 &&
    parts.every((part) => !/^R/i.test(part))
  ) {
    return {
      shape: "rectangular_block",
      error: "三段无 R 磨前规格请选择“方块”。",
    };
  }
  return null;
}

export function parseSpec(
  input: string,
  kind: SpecKind,
  shape: SpecShape,
): SpecPreview {
  const normalized = normalizeSpec(input);
  if (!normalized) {
    return {
      normalized,
      tokens: [],
      error: null,
      errors: [],
      warning: null,
      warnings: [],
    };
  }

  const invalid = normalized.match(/[^0-9R*().+\-/±]/);
  if (invalid) {
    const error = `包含不支持的字符“${invalid[0]}”。`;
    return {
      normalized,
      tokens: [],
      error,
      errors: [error],
      warning: null,
      warnings: [],
    };
  }

  let depth = 0;
  for (const character of normalized) {
    if (character === "(") depth += 1;
    if (character === ")") depth -= 1;
    if (depth < 0) break;
  }
  if (depth !== 0) {
    const error = "括号没有成对闭合。";
    return {
      normalized,
      tokens: [],
      error,
      errors: [error],
      warning: null,
      warnings: [],
    };
  }

  const parts = splitTopLevel(normalized);
  const labels = expectedTokenLabels(kind, shape);
  if (labels.length && parts.length !== labels.length) {
    const suggestion = detectSuggestedShape(kind, shape, parts);
    const error =
      suggestion?.error ??
      `当前形态需要 ${labels.length} 段，实际 ${parts.length} 段。`;
    return {
      normalized,
      tokens: [],
      error,
      errors: [error],
      warning: null,
      warnings: [],
      ...(suggestion
        ? {
            suggestedShape: suggestion.shape,
            suggestedShapeLabel: shapeLabel(suggestion.shape),
          }
        : {}),
    };
  }

  const tokens: SpecToken[] = [];
  const errors: string[] = [];
  const warnings: string[] = [];
  const specKey = key(kind, shape);
  const requiredTolIndex = REQUIRED_TOLERANCE_INDEX[specKey];
  const allowedTolIndices = ALLOWED_TOLERANCE_INDICES[specKey];

  parts.forEach((part, index) => {
    const label = labels[index] ?? `第 ${index + 1} 段`;
    if (!part) {
      errors.push(`${label}不能为空。`);
      tokens.push({
        label,
        raw: part,
        value: null,
        tolerance: null,
        toleranceBounds: null,
        radius: label.startsWith("R"),
      });
      return;
    }

    const match = part.match(
      /^(R)?([+-]?\d+(?:\.\d+)?)(?:\(([^()]*)\))?$/i,
    );
    if (!match) {
      errors.push(`${label}“${part}”无法解析。`);
      tokens.push({
        label,
        raw: part,
        value: null,
        tolerance: null,
        toleranceBounds: null,
        radius: part.startsWith("R") || label.startsWith("R"),
      });
      return;
    }

    const value = Number(match[2]);
    const validPositive = Number.isFinite(value) && value > 0;
    if (!validPositive) {
      errors.push(`${label}必须是大于 0 的数值。`);
    } else if (match[2].startsWith("+")) {
      errors.push(`${label}名义值不应包含 + 号。`);
    }

    const expectsRadius = label.startsWith("R");
    const hasRadiusPrefix = Boolean(match[1]);
    if (expectsRadius && !hasRadiusPrefix) {
      errors.push(`${label}必须以 R 开头，例如 R30。`);
    } else if (!expectsRadius && hasRadiusPrefix) {
      errors.push(`${label}不应包含 R 前缀。`);
    }

    const rawTolerance = match[3];
    let parsedTolerance: ParsedTolerance | null = null;
    if (rawTolerance !== undefined) {
      const toleranceAllowed = allowedTolIndices
        ? allowedTolIndices.has(index)
        : true;
      parsedTolerance = parseTolerance(rawTolerance);
      if (!toleranceAllowed) {
        if (kind === "finished" && shape === "bread_shape") {
          errors.push("馒头型成品规格不支持带公差，公差请写在成型磨前规格中。");
        } else {
          errors.push(`${label}不支持带公差，公差仅可写在弦宽或厚度上。`);
        }
      } else if (!parsedTolerance) {
        errors.push(
          `${label}的公差“${rawTolerance}”格式无效，请写成 +0.01/-0.01 或 ±0.01。`,
        );
      } else {
        const boundsError = validateToleranceBounds(
          value,
          parsedTolerance,
          label,
        );
        if (boundsError) {
          errors.push(boundsError);
        }
      }
    } else if (requiredTolIndex === index) {
      errors.push(
        `${label}必须带上下公差，例如 ${
          shape === "same_r_tile"
            ? "17.4(+0.02/-0.02) 或 17.4(±0.02)"
            : "8.6(-0.07/-0.09) 或 8.6(±0.01)"
        }。`,
      );
    }

    tokens.push({
      label,
      raw: part,
      value: Number.isFinite(value) ? value : null,
      tolerance: parsedTolerance?.formatted ?? null,
      toleranceBounds: parsedTolerance
        ? { upper: parsedTolerance.upper, lower: parsedTolerance.lower }
        : null,
      radius: hasRadiusPrefix || expectsRadius,
    });
  });

  if (
    kind === "preform" &&
    shape === "same_r_tile" &&
    tokens.length >= 2 &&
    tokens[0].value != null &&
    tokens[1].value != null &&
    tokens[0].value > 0 &&
    tokens[1].value > 0 &&
    Math.abs(tokens[0].value - tokens[1].value) > 1e-9
  ) {
    errors.push("同 R 瓦型磨前规格的两个 R 值必须相等。");
  }

  return {
    normalized,
    tokens,
    error: errors[0] ?? null,
    errors,
    warning: warnings[0] ?? null,
    warnings,
  };
}

export const validateSpecInput = parseSpec;

export interface ReliefPreview {
  count: number;
  diameter: number;
  radius: number;
}

export function parseRelief(input: string): ReliefPreview | null {
  const normalized = normalizeSpec(input);
  const match = normalized.match(/^(\d+)-(\d+(?:\.\d+)?)$/);
  if (!match) return null;
  const count = Number(match[1]);
  const diameter = Number(match[2]);
  if (
    !Number.isInteger(count) ||
    count !== 4 ||
    !Number.isFinite(diameter) ||
    diameter <= 0
  ) {
    return null;
  }
  return {
    count,
    diameter,
    radius: diameter / 2,
  };
}

export function validateReliefInput(input: string): string | null {
  const normalized = normalizeSpec(input);
  if (!normalized) return null;
  const match = normalized.match(/^(\d+)-(\d+(?:\.\d+)?)$/);
  if (!match) {
    return "避空格式应为“数量-直径”，例如 4-1 或 4-0.6。";
  }
  const count = Number(match[1]);
  const diameter = Number(match[2]);
  if (!Number.isInteger(count) || count !== 4) {
    return `避空数量必须为 4（四处侧部避空 + 中心固定 2-R0.50），当前为 ${match[1]}；请使用 4-1 或 4-0.6 等格式。`;
  }
  if (!Number.isFinite(diameter) || diameter <= 0) {
    return "避空直径必须大于 0。";
  }
  return null;
}

export function validateShapeCombination(
  finishedShape: "bread_shape" | "tile_shape",
  preformShape: "rectangular_block" | "same_r_tile",
): string | null {
  if (finishedShape === "bread_shape" && preformShape === "same_r_tile") {
    return "馒头型（单 R）成品不支持搭配“同 R 瓦型”成型磨前形态；请将成型磨前形态改为“方块”，或将成品形态改为“瓦型（双 R）”。";
  }
  return null;
}

const fixedFormatters = new Map<number, Intl.NumberFormat>();

export function formatFixedHalfUp(value: number, digits = 2): string {
  if (!Number.isFinite(value)) return "—";
  let formatter = fixedFormatters.get(digits);
  if (!formatter) {
    formatter = new Intl.NumberFormat("en-US", {
      useGrouping: false,
      minimumFractionDigits: digits,
      maximumFractionDigits: digits,
    });
    fixedFormatters.set(digits, formatter);
  }
  // Match global_rules.py for coordinate subtraction noise at exact half-steps.
  const magnitude = Math.abs(value);
  const scale = 10 ** digits;
  const midpoint = (Math.floor(magnitude * scale) + 0.5) / scale;
  const rounded = formatter.format(
    Math.abs(magnitude - midpoint) <= 1e-12 ? midpoint : magnitude,
  );
  return value < 0 && Number(rounded) !== 0 ? `-${rounded}` : rounded;
}

export function formatToleranceValue(
  upper: number | null | undefined,
  lower: number | null | undefined,
): string {
  if (upper == null && lower == null) return "—";
  const format = (value: number | null | undefined) =>
    value == null ? "—" : `${value > 0 ? "+" : ""}${formatFixedHalfUp(value, 2)}`;
  return `${format(upper)} / ${format(lower)}`;
}
