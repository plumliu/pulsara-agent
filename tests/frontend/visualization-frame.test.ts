import { describe, expect, it, vi } from 'vitest';
import {
  usableVisualizationRootRect,
  visualizationFrameMeasurementScript,
  visualizationLayoutMessageType,
} from '../../frontend/lib/visualization-frame';

describe('visualization frame geometry', () => {
  it('accepts a fully visible root and rejects ambiguous or unsafe boxes', () => {
    const box = { x: 100, y: 25, width: 420, height: 300 };
    expect(usableVisualizationRootRect(box, 960)).toEqual(box);
    expect(usableVisualizationRootRect({ ...box, width: 900 }, 960)).toBeNull();
    expect(usableVisualizationRootRect({ ...box, y: -1 }, 960)).toBeNull();
    expect(usableVisualizationRootRect({ ...box, height: Infinity }, 960)).toBeNull();
    expect(usableVisualizationRootRect({ ...box, width: 0 }, 960)).toBeNull();
    expect(usableVisualizationRootRect('not geometry', 960)).toBeNull();
    expect(usableVisualizationRootRect({ ...box, height: 1500 }, 960)?.height).toBe(1500);
  });

  it('selects a crop target and sends geometry, never content', () => {
    const frame = new DOMParser().parseFromString(
      '<main>Outside</main><section pulsara-viz-root>Private chart</section>' + visualizationFrameMeasurementScript, 'text/html',
    );
    const root = frame.querySelector('section')!;
    root.checkVisibility = () => true;
    const rect = new DOMRect(14, 18, 320, 180);
    root.getBoundingClientRect = () => rect;
    const postMessage = vi.fn();
    let resizeRoot!: () => void;
    class Resize {
      constructor(readonly callback: () => void) {}
      observe(target: Element) { if (target === root) resizeRoot = this.callback; }
      unobserve() {}
    }
    const run = new Function('document', 'window', 'parent', 'ResizeObserver', 'requestAnimationFrame',
      'innerWidth', 'innerHeight', frame.querySelector('script')!.textContent!);
    run(frame, new EventTarget(), {postMessage}, Resize, (report: () => void) => report(), 960, 540);
    frame.dispatchEvent(new Event('DOMContentLoaded'));
    rect.width = 480;
    resizeRoot();
    const report = (width: number) => ({
      type: visualizationLayoutMessageType, mode: 'root', viewport: {width: 960, height: 540},
      rect: {x: 14, y: 18, width, height: 180},
    });
    expect(postMessage.mock.calls).toEqual([[report(320), '*'], [report(480), '*']]);
  });
});
