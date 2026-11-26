import { useEffect, useRef, useState } from 'react';
import { cn } from '@/lib/utils';

export interface SquaresProps {
  className?: string;
  squareSize?: number;
  speed?: number;
  borderColor?: string;
  accentFillColor?: string;
}

/**
 * React Bits #1/2 (Public Pages Only):
 * Minimal 2D HTML5 <canvas> geometric grid inspired by kitchen pass tiles & order chits.
 * Checks `prefers-reduced-motion: reduce`, draws 1 static frame when active, and cancels rAF on change.
 */
export function Squares({
  className,
  squareSize = 44,
  speed = 0.25,
  borderColor = 'rgba(246, 242, 233, 0.08)',
  accentFillColor = 'rgba(232, 168, 56, 0.09)',
}: SquaresProps) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const [reducedMotion, setReducedMotion] = useState<boolean>(() => {
    if (typeof window === 'undefined' || !window.matchMedia) return false;
    return window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  });

  useEffect(() => {
    if (typeof window === 'undefined' || !window.matchMedia) return;

    const mql = window.matchMedia('(prefers-reduced-motion: reduce)');
    setReducedMotion(mql.matches);

    const handleChange = (event: MediaQueryListEvent) => {
      setReducedMotion(event.matches);
    };

    if (typeof mql.addEventListener === 'function') {
      mql.addEventListener('change', handleChange);
      return () => mql.removeEventListener('change', handleChange);
    }
    if (typeof mql.addListener === 'function') {
      mql.addListener(handleChange);
      return () => mql.removeListener(handleChange);
    }
    return undefined;
  }, []);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;

    let ctx: CanvasRenderingContext2D | null = null;
    try {
      ctx = canvas.getContext('2d');
    } catch {
      ctx = null;
    }
    if (!ctx) return;

    let rafId = 0;
    let offset = 0;

    const syncDimensions = () => {
      const parent = canvas.parentElement;
      const width = parent?.clientWidth || 960;
      const height = parent?.clientHeight || 520;
      if (canvas.width !== width) canvas.width = width;
      if (canvas.height !== height) canvas.height = height;
    };

    const drawGrid = (shift: number) => {
      if (!ctx) return;
      const { width, height } = canvas;
      ctx.clearRect(0, 0, width, height);

      const startX = -(shift % squareSize);
      const startY = -(shift % squareSize);

      ctx.strokeStyle = borderColor;
      ctx.lineWidth = 1;

      let colIdx = 0;
      for (let x = startX; x < width + squareSize; x += squareSize) {
        let rowIdx = 0;
        for (let y = startY; y < height + squareSize; y += squareSize) {
          if ((colIdx + rowIdx) % 11 === 0) {
            ctx.fillStyle = accentFillColor;
            ctx.fillRect(x + 1, y + 1, squareSize - 2, squareSize - 2);
          }
          ctx.strokeRect(x, y, squareSize, squareSize);
          rowIdx++;
        }
        colIdx++;
      }
    };

    syncDimensions();
    drawGrid(0);

    const handleResize = () => {
      syncDimensions();
      drawGrid(offset);
    };
    window.addEventListener('resize', handleResize);

    if (reducedMotion) {
      return () => {
        window.removeEventListener('resize', handleResize);
      };
    }

    const tick = () => {
      offset = (offset + speed) % squareSize;
      drawGrid(offset);
      rafId = window.requestAnimationFrame(tick);
    };

    rafId = window.requestAnimationFrame(tick);

    return () => {
      if (rafId) {
        window.cancelAnimationFrame(rafId);
      }
      window.removeEventListener('resize', handleResize);
    };
  }, [reducedMotion, squareSize, speed, borderColor, accentFillColor]);

  return (
    <canvas
      ref={canvasRef}
      data-slot="public-squares-canvas"
      data-reduced-motion={reducedMotion ? 'true' : 'false'}
      aria-hidden="true"
      className={cn(
        'pointer-events-none absolute inset-0 h-full w-full',
        className,
      )}
    />
  );
}
