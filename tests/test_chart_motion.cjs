const { test } = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const source = readFileSync(path.join(__dirname, "../quant_orchestrator/watch/static/chart-motion.js"), "utf8");

class RecordingPath {
  constructor(original) { this.vertices = original ? original.vertices.slice() : []; }
  moveTo(x, y) { this.vertices.push([x, y]); }
  lineTo(x, y) { this.vertices.push([x, y]); }
  closePath() {}
}

function gradient(...coordinates) {
  return { coordinates, stops: [], addColorStop(at, color) { this.stops.push([at, color]); } };
}

function chartFixture() {
  const pending = new Map();
  let clock = 0;
  let nextId = 0;
  let onPreferenceChange;
  const preference = {
    matches: false,
    addEventListener(_, listener) { onPreferenceChange = listener; },
  };
  const window = { matchMedia: () => preference };
  const document = {
    hidden: false,
    createElement(name) {
      assert.equal(name, "canvas");
      return { getContext: () => ({ createLinearGradient: gradient, fillRect() {} }) };
    },
  };
  vm.runInNewContext(source, {
    window, document, performance: { now: () => clock }, Path2D: RecordingPath,
    requestAnimationFrame(fn) { pending.set(++nextId, fn); return nextId; },
    cancelAnimationFrame(id) { pending.delete(id); },
  });
  const motion = new window.ChartSeriesMotion();
  const frames = [];
  let primitive;
  const bars = Array.from({ length: 5 }, (_, index) => ({ t: 60 * index }));
  const stockData = [{ time: 0, value: 10 }, { time: 180, value: 34 }, { time: 240, value: 20 }];
  const volumeData = bars.map(({ t }, i) => ({ time: t, value: 20 + i * 4, color: "teal" }));

  function series(data, style) {
    return {
      data: () => data,
      options: () => ({ ...style }),
      priceToCoordinate: value => 100 - value,
      setData(next) { data = next; },
      applyOptions(next) { Object.assign(style, next); },
      attachPrimitive(next) { primitive = next; next.attached({ requestUpdate: paint }); },
      detachPrimitive() { primitive = null; },
    };
  }
  const stock = series(stockData, { visible: true, lineVisible: true, lineWidth: 2, lineColor: "red", topColor: "red", bottomColor: "transparent" });
  const volume = series(volumeData, { visible: true, base: 0 });
  const scale = {
    timeToCoordinate: t => 5 + t / 60 * 10,
    logicalToCoordinate: i => 5 + i * 10,
    getVisibleLogicalRange: () => ({ from: 0, to: 4 }),
    options: () => ({ barSpacing: 10 }),
  };
  function paint() {
    const frame = { cursor: motion.cursor, columns: [] };
    const priceContext = {
      save() {}, restore() {}, fill() {}, fillRect() {}, createLinearGradient: gradient,
      clip(path) { frame.area = path.vertices; },
      drawImage(tile, x, y, width) { frame.areaRamp = [x, x + width]; },
      stroke(path) {
        frame.tip = path.vertices.at(-1);
        frame.ink = this.strokeStyle;
      },
    };
    const volumeContext = {
      fillRect(left, top, width, height) {
        const minute = Math.round((left + width / 2 - 5) / 10);
        frame.columns.push({ minute, top, height });
      },
    };
    primitive.paneViews()[0].renderer().draw({
      useBitmapCoordinateSpace: fn => fn({ context: volumeContext, horizontalPixelRatio: 1, verticalPixelRatio: 1 }),
      useMediaCoordinateSpace: fn => fn({ context: priceContext, mediaSize: { width: 50, height: 100 } }),
    });
    frames.push(frame);
  }
  return {
    motion, frames, pending, stock, volume, volumeData,
    play() { motion.playNative({ timeScale: () => scale }, { stock, volume }, bars); },
    advance(time) {
      clock = time;
      const callbacks = [...pending.values()];
      pending.clear();
      for (const callback of callbacks) callback(time);
    },
    reduce() { preference.matches = true; onPreferenceChange(); },
    attached: () => primitive !== null,
  };
}

test("sparse stock samples interpolate continuously and volume rises from its minute's baseline", () => {
  const f = chartFixture();
  f.play();
  const end = f.motion.arrival.at(-1) + f.motion.tail;
  const step = Math.min(f.motion.arrival[1], f.motion.tail) / 6;
  for (let t = 0; t < end; t += step) f.advance(t);
  f.advance(end);
  const gap = f.frames.filter(({ cursor }) => cursor > 1 && cursor < 2);
  assert.ok(gap.length > 1, "sample the moving price tip inside a two-minute data gap");
  for (const { cursor, tip: [x, y], ink, area, areaRamp } of gap) {
    assert.ok(Math.abs(x - (5 + cursor * 10)) < 1e-6);
    assert.ok(Math.abs(y - (90 - cursor * 8)) < 1e-6);
    assert.deepEqual(ink.stops, [[0, "red"], [1, "transparent"]]);
    assert.ok(areaRamp[0] < x && Math.abs(areaRamp[1] - x) < 1e-6, "the soft edge ends at the actual price point");
    assert.deepEqual(area.at(-3), [x, y], "the area gradient is clipped to the same price path");
  }
  const heights = [];
  for (const { cursor, columns } of f.frames) {
    for (const { minute, top, height } of columns) {
      assert.ok(minute <= cursor, "the next minute may not draw before the price tip arrives");
      assert.equal(top + height, 101, "all volume bars grow from the same pixel baseline");
      if (minute === 1) heights.push(height);
    }
  }
  assert.ok(heights.some(height => height > 1 && height < 25), "the same minute draws a partial-height column");
  assert.equal(heights.at(-1), 25, "the column settles at its quoted volume");
  assert.deepEqual(heights, [...heights].sort((a, b) => a - b));
  assert.equal(f.motion.active, false);
  assert.equal(f.pending.size, 0);
});

test("full-session playback begins on the first paint and limits 60 Hz jumps on desktop and mobile", () => {
  for (const { width, earliest, latest, maxStep } of [
    { width: 840, earliest: 390, latest: 445, maxStep: 42 },
    { width: 320, earliest: 300, latest: 350, maxStep: 22 },
  ]) {
    const f = chartFixture();
    // Cover successive selections at the same size: a repeat must not speed up.
    for (const start of [0, 500]) {
      f.advance(start);
      const positions = [];
      let elapsed = 0;
      f.motion.play(242, () => positions.push(f.motion.cursor * width / 241), () => {}, width);
      assert.ok(positions[0] > 0 && positions[0] < width * 0.04, "the first paint includes a short line");
      while (f.pending.size && elapsed < latest) {
        elapsed += 1000 / 60;
        f.advance(start + elapsed);
      }
      assert.equal(f.pending.size, 0);
      assert.ok(elapsed >= earliest && elapsed <= latest, `unexpected duration at ${width}px: ${elapsed}ms`);
      assert.equal(positions.at(-1), width);
      for (let i = 1; i < positions.length; i++) {
        const step = positions[i] - positions[i - 1];
        assert.ok(step >= 0 && step <= maxStep, `tip moved ${step}px in one frame at ${width}px`);
      }
    }
  }
});

for (const stop of ["finish", "reduce"]) {
  test(`${stop} immediately restores native series and cancels the outstanding frame`, () => {
    const f = chartFixture();
    f.play();
    f.advance(0);
    f.advance(f.motion.arrival[1] / 2);
    assert.equal(f.attached(), true);
    assert.equal(f.stock.options().lineVisible, false);
    assert.ok(f.volume.data().every(point => point.color === "transparent"));
    assert.equal(f.pending.size, 1);
    const drawn = f.frames.length;
    if (stop === "finish") f.motion.finish();
    else {
      f.reduce();
      assert.equal(f.motion.canPlay(5), false);
    }
    assert.equal(f.attached(), false);
    assert.equal(f.motion.active, false);
    assert.equal(f.motion.cursor, Infinity);
    assert.equal(f.stock.options().lineVisible, true);
    assert.equal(f.stock.options().topColor, "red");
    assert.deepEqual(f.volume.data(), f.volumeData);
    assert.equal(f.pending.size, 0);
    f.advance(160);
    assert.equal(f.frames.length, drawn);
  });
}
