import test from "node:test";
import assert from "node:assert/strict";
import {
  exampleSpec,
  expandSymmetricTolerances,
  expectedTokenLabels,
  formatToleranceValue,
  normalizeSpec,
  parseRelief,
  parseSpec,
  parseTolerance,
  specHint,
  splitTopLevel,
  validateSpecInput,
  validateToleranceBounds,
} from "../src/spec.ts";

test("normalizeSpec accepts pasted CAD punctuation and +- shorthand", () => {
  assert.equal(
    normalizeSpec(" 42.6×8.6（-0.07／-0.09）＊2.1(+0.01/−0.01) "),
    "42.6*8.6(-0.07/-0.09)*2.1(+0.01/-0.01)",
  );
  assert.equal(normalizeSpec("Ｒ９.６＊４２.６＊８.６＊２.１"), "R9.6*42.6*8.6*2.1");
  assert.equal(
    normalizeSpec("42.6*8.6(+-0.01)*2.1（±0.02）"),
    "42.6*8.6(±0.01)*2.1(±0.02)",
  );
});

test("expandSymmetricTolerances converts symmetric shorthands to upper/lower pairs", () => {
  assert.equal(
    expandSymmetricTolerances("42.6*8.6(±0.01)*2.1(+-0.02)"),
    "42.6*8.6(+0.01/-0.01)*2.1(+0.02/-0.02)",
  );
  assert.equal(
    expandSymmetricTolerances("42.6*8.6(-0.07/-0.09)*2.1(+0.01/-0.01)"),
    "42.6*8.6(-0.07/-0.09)*2.1(+0.01/-0.01)",
  );
});

test("finished bread spec uses canonical R * length * width * thickness order", () => {
  assert.deepEqual(expectedTokenLabels("finished", "bread_shape"), [
    "R",
    "长度",
    "宽度",
    "厚度",
  ]);
  assert.equal(specHint("finished", "bread_shape"), "R * 长度 * 宽度 * 厚度");
  assert.equal(exampleSpec("finished", "bread_shape"), "R9.6*42.6*8.6*2.1");

  const parsed = parseSpec("R9.6*42.6*8.6*2.1", "finished", "bread_shape");
  assert.equal(parsed.error, null);
  assert.deepEqual(
    parsed.tokens.map((token) => [token.label, token.value]),
    [
      ["R", 9.6],
      ["长度", 42.6],
      ["宽度", 8.6],
      ["厚度", 2.1],
    ],
  );
});

test("splitTopLevel ignores separators inside tolerances", () => {
  assert.deepEqual(
    splitTopLevel("42.6*8.6(-0.07/-0.09)*2.1(+0.01/-0.01)"),
    ["42.6", "8.6(-0.07/-0.09)", "2.1(+0.01/-0.01)"],
  );
});

test("parseTolerance parses explicit and symmetric tolerances", () => {
  assert.deepEqual(parseTolerance("±0.01"), {
    upper: 0.01,
    lower: -0.01,
    symmetric: true,
    formatted: "±0.01",
    canonical: "+0.01/-0.01",
  });
  assert.deepEqual(parseTolerance("+-0.02"), {
    upper: 0.02,
    lower: -0.02,
    symmetric: true,
    formatted: "±0.02",
    canonical: "+0.02/-0.02",
  });
  assert.deepEqual(parseTolerance("-0.07/-0.09"), {
    upper: -0.07,
    lower: -0.09,
    symmetric: false,
    formatted: "-0.07 / -0.09",
    canonical: "-0.07/-0.09",
  });
  assert.equal(parseTolerance("-0.07/-0.09/-0.01"), null);
});

test("validateToleranceBounds rejects inverted tolerances and non-positive lower bound", () => {
  assert.equal(
    validateToleranceBounds(8.6, { upper: -0.07, lower: -0.09 }, "宽度"),
    null,
  );
  assert.match(
    validateToleranceBounds(8.6, { upper: -0.09, lower: -0.07 }, "宽度") ?? "",
    /不能小于下公差/,
  );
  assert.match(
    validateToleranceBounds(1.0, { upper: 0.1, lower: -1.0 }, "宽度") ?? "",
    /下限尺寸必须大于 0/,
  );
});

test("parseSpec reads a block preform with explicit or symmetric tolerances", () => {
  const result = parseSpec(
    "42.6*8.6(-0.07/-0.09)*2.1(+0.01/-0.01)",
    "preform",
    "rectangular_block",
  );
  assert.equal(result.error, null);
  assert.deepEqual(result.errors, []);
  assert.equal(result.tokens.length, 3);
  assert.deepEqual(
    result.tokens.map((token) => token.label),
    ["长度", "宽度", "厚度"],
  );
  assert.equal(result.tokens[1].value, 8.6);
  assert.equal(result.tokens[1].tolerance, "-0.07 / -0.09");
  assert.deepEqual(result.tokens[1].toleranceBounds, {
    upper: -0.07,
    lower: -0.09,
  });

  const symmetric = validateSpecInput(
    "42.6*8.6(±0.01)*2.1(+-0.02)",
    "preform",
    "rectangular_block",
  );
  assert.equal(symmetric.error, null);
  assert.equal(symmetric.tokens[1].tolerance, "±0.01");
  assert.deepEqual(symmetric.tokens[1].toleranceBounds, {
    upper: 0.01,
    lower: -0.01,
  });
});

test("parseSpec reads a tile finished spec and same-R tile preform", () => {
  const result = parseSpec(
    "R30*R28*17.4*23.5*3.95",
    "finished",
    "tile_shape",
  );
  assert.equal(result.error, null);
  assert.equal(result.tokens.length, 5);
  assert.equal(result.tokens[0].radius, true);
  assert.equal(result.tokens[2].label, "弦宽");

  const sameR = parseSpec(
    "R30*R30*17.4(±0.02)*23.5*3.95(+0.01/-0.01)",
    "preform",
    "same_r_tile",
  );
  assert.equal(sameR.error, null);

  const mismatchedR = parseSpec(
    "R30*R28*17.4(±0.02)*23.5*3.95(+0.01/-0.01)",
    "preform",
    "same_r_tile",
  );
  assert.match(mismatchedR.error ?? "", /两个 R 值必须相等/);
});

test("parseSpec rejects wrong segment count and exposes 1-click shape suggestions", () => {
  const shortBread = parseSpec("R9.6*42.6", "finished", "bread_shape");
  assert.match(shortBread.error ?? "", /需要 4 段/);
  assert.equal(shortBread.suggestedShape, undefined);

  const doubleRInBread = parseSpec(
    "R27.03*R23.53*5.24*40*3.5",
    "finished",
    "bread_shape",
  );
  assert.equal(doubleRInBread.error, "双 R 规格请选择“瓦型（双 R）”。");
  assert.equal(doubleRInBread.suggestedShape, "tile_shape");
  assert.equal(doubleRInBread.suggestedShapeLabel, "瓦型（双 R）");
  assert.equal(
    parseSpec("R27.03*R23.53*5.24*40*3.5", "finished", "tile_shape").error,
    null,
  );

  const singleRInTile = parseSpec(
    "R9.6*42.6*8.6*2.1",
    "finished",
    "tile_shape",
  );
  assert.match(singleRInTile.error ?? "", /馒头型（单 R）/);
  assert.equal(singleRInTile.suggestedShape, "bread_shape");
  assert.equal(singleRInTile.suggestedShapeLabel, "馒头型（单 R）");

  const sameRInBlock = parseSpec(
    "R30*R30*17.4(+0.02/-0.02)*23.5*3.95",
    "preform",
    "rectangular_block",
  );
  assert.equal(sameRInBlock.suggestedShape, "same_r_tile");

  const blockInSameR = parseSpec(
    "42.6*8.6(-0.07/-0.09)*2.1",
    "preform",
    "same_r_tile",
  );
  assert.equal(blockInSameR.suggestedShape, "rectangular_block");
});

test("parseSpec promotes invalid segments, non-positive values, missing R, inverted/missing tolerances to errors", () => {
  const unbalanced = parseSpec(
    "42.6*8.6(-0.07/-0.09",
    "preform",
    "rectangular_block",
  );
  assert.match(unbalanced.error ?? "", /括号/);

  const malformedTol = parseSpec(
    "42.6*8.6(-0.07/-0.09/-0.01)*2.1",
    "preform",
    "rectangular_block",
  );
  assert.match(malformedTol.error ?? "", /公差/);
  assert.equal(malformedTol.tokens[1].value, 8.6);

  const invertedTol = parseSpec(
    "42.6*8.6(-0.09/-0.07)*2.1",
    "preform",
    "rectangular_block",
  );
  assert.match(invertedTol.error ?? "", /不能小于下公差/);

  const negativeLowerBound = parseSpec(
    "42.6*0.5(+0.1/-0.6)*2.1",
    "preform",
    "rectangular_block",
  );
  assert.match(negativeLowerBound.error ?? "", /下限尺寸必须大于 0/);

  const missingPreformWidthTol = parseSpec(
    "42.6*8.6*2.1(+0.01/-0.01)",
    "preform",
    "rectangular_block",
  );
  assert.match(missingPreformWidthTol.error ?? "", /宽度必须带上下公差/);

  const missingChordTol = parseSpec(
    "R30*R30*17.4*23.5*3.95",
    "preform",
    "same_r_tile",
  );
  assert.match(missingChordTol.error ?? "", /弦宽必须带上下公差/);

  const zeroValue = parseSpec("R9.6*0*8.6*2.1", "finished", "bread_shape");
  assert.match(zeroValue.error ?? "", /大于 0/);

  const negativeValue = parseSpec(
    "R9.6*-42.6*8.6*2.1",
    "finished",
    "bread_shape",
  );
  assert.match(negativeValue.error ?? "", /大于 0/);

  const missingRadiusPrefix = parseSpec(
    "9.6*42.6*8.6*2.1",
    "finished",
    "bread_shape",
  );
  assert.match(missingRadiusPrefix.error ?? "", /必须以 R 开头/);

  const unparseableSegment = parseSpec(
    "R9.6*42.6.1*8.6*2.1",
    "finished",
    "bread_shape",
  );
  assert.match(unparseableSegment.error ?? "", /无法解析/);
});

test("parseRelief understands the 4-1 convention", () => {
  assert.deepEqual(parseRelief("4-1"), { count: 4, diameter: 1, radius: 0.5 });
  assert.deepEqual(parseRelief("4−0.5"), {
    count: 4,
    diameter: 0.5,
    radius: 0.25,
  });
  assert.equal(parseRelief("four"), null);
  assert.equal(parseRelief("4-0"), null);
});

test("formatToleranceValue formats upper and lower tolerances", () => {
  assert.equal(formatToleranceValue(0.01, -0.02), "+0.01 / -0.02");
  assert.equal(formatToleranceValue(null, null), "—");
});
