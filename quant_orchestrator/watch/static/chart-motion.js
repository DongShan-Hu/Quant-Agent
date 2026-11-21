(() => {
  "use strict";

  // One playhead for the price path, its comparison lines and minute volume.
  // A column starts at its minute and settles briefly behind the price tip.
  class ChartSeriesMotion {
    constructor() {
      this.preference = window.matchMedia("(prefers-reduced-motion: reduce)");
      this.preference.addEventListener("change", () => {
        if (this.preference.matches) this.finish();
      });
      this.active = false;
      this.cursor = Infinity;
    }

    canPlay(count) {
      return count > 1 && !this.preference.matches && !document.hidden;
    }

    play(count, redraw, settle, plotWidth = 720) {
      this.finish();
      const widthBudget = Math.max(0, Math.min(100, (plotWidth - 280) * 0.2));
      const travel = Math.min(384, 99 + 12 * Math.sqrt(count) + widthBudget);
      const tail = 40;
      // Almost uniform screen velocity avoids leaping through the opening minutes
      // on a wide monitor. The small taper leads into the final settlement.
      const arrival = Array.from({ length: count }, (_, i) => {
        const u = i / (count - 1);
        return travel * u * (0.94 + 0.06 * u);
      });
      this.active = true;
      this.cursor = 0;
      this.arrival = arrival;
      this.elapsed = 0;
      this.tail = tail;
      this.settle = settle;
      // Seed a short opening segment on the first paint, even at 120 Hz.
      const origin = performance.now() - 6;
      let minute = 0;
      let exposedMinute = 0;
      const indexAt = (index, time) => index + (index === count - 1 ? 0 :
        (time - arrival[index]) / (arrival[index + 1] - arrival[index]));
      const frame = (now) => {
        this.elapsed = Math.max(this.elapsed, now - origin);
        if (this.elapsed >= travel + tail) {
          this.finish();
          return;
        }
        while (minute + 1 < count && arrival[minute + 1] <= this.elapsed) minute++;
        this.cursor = indexAt(minute, this.elapsed);
        const exposedTime = Math.max(0, this.elapsed - 35);
        while (exposedMinute + 1 < count && arrival[exposedMinute + 1] <= exposedTime) exposedMinute++;
        this.exposedCursor = indexAt(exposedMinute, exposedTime);
        this.frameId = requestAnimationFrame(frame);
        redraw();
      };
      frame(performance.now());
    }

    barFraction(i) {
      if (!this.active) return 1;
      const u = Math.min(1, Math.max(0, (this.elapsed - this.arrival[i]) / this.tail));
      return 1 - (1 - u) ** 3;
    }

    softEdge(x) {
      const at = index => {
        const left = Math.floor(index);
        const right = Math.min(x.length - 1, left + 1);
        return x[left] + (x[right] - x[left]) * (index - left);
      };
      return { from: at(this.exposedCursor), to: at(this.cursor) };
    }

    finish() {
      if (!this.active) return;
      cancelAnimationFrame(this.frameId);
      this.active = false;
      this.cursor = Infinity;
      this.settle();
      this.settle = null;
      this.arrival = null;
    }

    playNative(chart, seriesMap, bars, plotWidth) {
      const indices = new Map(bars.map((bar, i) => [bar.t, i]));
      const tracks = [];
      for (const [key, series] of Object.entries(seriesMap)) {
        const style = series.options();
        if (!style.visible) continue;
        const data = series.data();
        const points = data.filter(p => Number.isFinite(p.value) && indices.has(p.time))
          .map(p => ({ ...p, index: indices.get(p.time) }));
        if (!points.length) continue;
        // Two distinct prices detect vertical zoom and panning without projecting
        // every minute again. Each series can use a different price scale.
        let low = points[0], high = points[0];
        for (const point of points) {
          if (point.value < low.value) low = point;
          if (point.value > high.value) high = point;
        }
        tracks.push({ key, series, style, data, points, low, high });
      }
      if (!tracks.length) return;

      // Keep the full data in the chart so its grid, scales, current-price
      // labels and crosshair all keep their real coordinates during playback.
      for (const { key, series, data } of tracks) {
        if (key === "volume") {
          series.setData(data.map(p => ({ ...p, color: "transparent" })));
        } else if (key === "stock") {
          series.applyOptions({ lineVisible: false, topColor: "transparent", bottomColor: "transparent" });
        } else {
          series.applyOptions({ lineVisible: false });
        }
      }

      const scale = chart.timeScale();
      const volume = tracks.find(track => track.key === "volume");
      let projection;
      const renderer = {
        draw: target => {
          if (!this.active) return;
          const range = scale.getVisibleLogicalRange();
          if (!range) return;
          target.useMediaCoordinateSpace(({ context, mediaSize }) => {
            target.useBitmapCoordinateSpace(scope => {
              const { horizontalPixelRatio, verticalPixelRatio } = scope;
              const layoutChanged = !projection || projection.width !== mediaSize.width ||
                projection.height !== mediaSize.height || projection.horizontalPixelRatio !== horizontalPixelRatio ||
                projection.verticalPixelRatio !== verticalPixelRatio ||
                projection.from !== range.from || projection.to !== range.to;
              if (layoutChanged) {
                const x = bars.map(bar => scale.timeToCoordinate(bar.t));
                const spacing = scale.options().barSpacing;
                projection = { ...mediaSize, horizontalPixelRatio, verticalPixelRatio, ...range, x, spacing };
                if (volume) volume.columns = this.volumeColumns(volume, x, scale, range, spacing, horizontalPixelRatio);
              }
              for (const track of tracks) {
                if (!layoutChanged &&
                    track.series.priceToCoordinate(track.low.value) === track.low.projectedY &&
                    track.series.priceToCoordinate(track.high.value) === track.high.projectedY) continue;
                for (const point of track.points) point.projectedY = track.series.priceToCoordinate(point.value);
              }
              if (volume) this.drawVolume(scope, volume);
            });
            const { x, spacing } = projection;
            const { from, to } = this.softEdge(x);
            for (const track of tracks) {
              if (track !== volume) this.drawLine(context, track, x, mediaSize.height, spacing, from, to);
            }
          });
        },
      };
      const views = [{ renderer: () => renderer }];
      let repaint;
      const primitive = { attached: ({ requestUpdate }) => { repaint = requestUpdate; }, paneViews: () => views };
      const host = tracks[tracks.length - 1].series;
      host.attachPrimitive(primitive);
      this.play(bars.length, () => repaint(), () => {
        host.detachPrimitive(primitive);
        for (const { key, series, style, data } of tracks) {
          if (key === "volume") series.setData(data);
          else if (key === "stock") series.applyOptions({
            lineVisible: style.lineVisible, topColor: style.topColor, bottomColor: style.bottomColor,
          });
          else series.applyOptions({ lineVisible: style.lineVisible });
        }
      }, plotWidth);
    }

    // Match the bundled v4.2 histogram's bitmap bounds, including its one-bar
    // viewport overscan and equalization of narrow columns on high-DPI screens.
    volumeColumns(track, x, scale, range, spacing, pixelRatio) {
      const firstX = scale.logicalToCoordinate(Math.floor(range.from));
      const lastX = scale.logicalToCoordinate(Math.ceil(range.to));
      const points = track.points;
      let start = 0;
      while (start < points.length && x[points[start].index] < firstX) start++;
      let end = start;
      while (end < points.length && x[points[end].index] <= lastX) end++;
      if (start === points.length || end === 0) return [];
      const step = spacing * pixelRatio;
      const gap = Math.ceil(step) <= 1 ? 0 : Math.max(1, Math.floor(pixelRatio));
      const width = Math.round(step) - gap;
      const columns = points.slice(Math.max(0, start - 1), end + 1).map(point => {
        const exact = x[point.index] * pixelRatio;
        const center = Math.round(exact);
        const left = center - Math.floor(width / 2);
        return { point, exact, center, left, right: left + width - 1 };
      });
      for (let i = 1; i < columns.length; i++) {
        const prev = columns[i - 1], next = columns[i];
        const adjacent = Math.round((next.exact - prev.exact) / step) === 1;
        if (!adjacent || next.left - prev.right === gap + 1) continue;
        if (prev.center > prev.exact) prev.right = next.left - gap - 1;
        else next.left = prev.right + gap + 1;
      }
      let narrowest = Math.ceil(step);
      for (const col of columns) {
        col.right = Math.max(col.left, col.right);
        narrowest = Math.min(narrowest, col.right - col.left + 1);
      }
      if (gap > 0 && narrowest < 4) {
        for (const col of columns) {
          if (col.right - col.left + 1 <= narrowest) continue;
          if (col.center > col.exact) col.right--;
          else col.left++;
        }
      }
      return columns;
    }

    drawVolume({ context, verticalPixelRatio }, track) {
      const base = track.series.priceToCoordinate(track.style.base);
      if (base === null) return;
      const stroke = Math.max(1, Math.floor(verticalPixelRatio));
      const halfStroke = Math.floor(stroke / 2);
      const baseline = Math.round(base * verticalPixelRatio) - halfStroke;
      for (const col of track.columns) {
        if (col.point.index > this.cursor) break;
        const fraction = this.barFraction(col.point.index);
        if (fraction === 0) continue;
        const y = col.point.projectedY;
        if (y === null) continue;
        const tip = Math.round((fraction === 1 ? y : base + (y - base) * fraction) * verticalPixelRatio);
        const top = Math.min(tip, baseline);
        const bottom = tip <= baseline ? baseline + stroke : tip - halfStroke + stroke;
        context.fillStyle = col.point.color || track.style.color;
        context.fillRect(col.left, top, col.right - col.left + 1, bottom - top);
      }
    }

    drawLine(ctx, track, x, height, spacing, tailStartX, tailEndX) {
      const { key, style, points } = track;
      if (points[0].index > this.cursor) return;
      const path = new Path2D();
      let firstX, lastX, lastY, lastIndex;
      for (const point of points) {
        let px = x[point.index];
        let py = point.projectedY;
        if (px === null || py === null) continue;
        const ahead = point.index > this.cursor;
        if (ahead && lastIndex === undefined) break;
        if (ahead) {
          const fraction = (this.cursor - lastIndex) / (point.index - lastIndex);
          px = lastX + (px - lastX) * fraction;
          py = lastY + (py - lastY) * fraction;
        }
        if (firstX === undefined) { firstX = px; path.moveTo(px, py); }
        else path.lineTo(px, py);
        lastX = px;
        lastY = py;
        lastIndex = point.index;
        if (ahead) break;
      }
      if (lastX === undefined) return;
      // The native line renderer gives an isolated observation one slot of ink.
      if (points.length === 1) {
        firstX -= spacing / 2;
        lastX += spacing / 2;
        path.moveTo(firstX, lastY);
        path.lineTo(lastX, lastY);
      }
      ctx.save();
      const soft = tailEndX - tailStartX > 0.5 && lastX > tailStartX;
      if (key === "stock") {
        const area = new Path2D(path);
        area.lineTo(lastX, height); area.lineTo(firstX, height); area.closePath();
        const fill = ctx.createLinearGradient(0, 0, 0, height);
        fill.addColorStop(0, style.topColor); fill.addColorStop(1, style.bottomColor);
        ctx.fillStyle = fill;
        if (soft) {
          // The fill at the newest samples gains opacity over the same few frames
          // as the line. This affects only the ink inside the true price path.
          if (!track.edgeFill) {
            const tile = document.createElement("canvas");
            tile.width = tile.height = 128;
            const g = tile.getContext("2d");
            const vertical = g.createLinearGradient(0, 0, 0, tile.height);
            vertical.addColorStop(0, style.topColor);
            vertical.addColorStop(1, style.bottomColor);
            g.fillStyle = vertical;
            g.fillRect(0, 0, tile.width, tile.height);
            const ramp = g.createLinearGradient(0, 0, tile.width, 0);
            ramp.addColorStop(0, "#fff"); ramp.addColorStop(1, "transparent");
            g.globalCompositeOperation = "destination-in";
            g.fillStyle = ramp;
            g.fillRect(0, 0, tile.width, tile.height);
            track.edgeFill = tile;
          }
          ctx.save();
          ctx.clip(area);
          if (tailStartX > firstX) ctx.fillRect(firstX, 0, tailStartX - firstX, height);
          ctx.drawImage(track.edgeFill, tailStartX, 0, tailEndX - tailStartX, height);
          ctx.restore();
        } else {
          ctx.fill(area);
        }
      }
      ctx.lineWidth = style.lineWidth;
      ctx.lineJoin = "round";
      const color = style.lineColor || style.color;
      if (soft) {
        const exposure = ctx.createLinearGradient(tailStartX, 0, tailEndX, 0);
        exposure.addColorStop(0, color);
        exposure.addColorStop(1, "transparent");
        ctx.strokeStyle = exposure;
      } else ctx.strokeStyle = color;
      if (style.lineStyle === 2) ctx.setLineDash([2 * style.lineWidth, 2 * style.lineWidth]);
      ctx.stroke(path);
      ctx.restore();
    }
  }

  window.ChartSeriesMotion = ChartSeriesMotion;
})();
