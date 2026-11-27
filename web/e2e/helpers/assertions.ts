import { expect, type BrowserContext, type Page } from '@playwright/test';

export interface TapTargetViolation {
  descriptor: string;
  width: number;
  height: number;
}

/**
 * Helper 1: Verify every visible interactive control inside scope (default: <main>)
 * meets minimum touch dimensions (>= 44x44 px) and zero horizontal viewport overflow.
 */
export async function assertMinTapTargets(
  page: Page,
  minPx = 44,
  scopeSelector = 'main',
): Promise<void> {
  const scope = page.locator(scopeSelector).first();
  await expect(scope).toBeVisible();

  const interactive = scope.locator(
    'button, [role="button"], [role="checkbox"], [role="switch"], input:not([type="hidden"]), select, a[href], [role="tab"]',
  );
  const count = await interactive.count();
  expect(count, 'Expected interactive controls on /today').toBeGreaterThan(0);

  const violations: TapTargetViolation[] = [];
  for (let i = 0; i < count; i++) {
    const el = interactive.nth(i);
    const meta = await el.evaluate((node) => {
      const htmlEl = node as HTMLElement;
      let cur: HTMLElement | null = htmlEl;
      while (cur) {
        const cs = getComputedStyle(cur);
        if (cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity) === 0) {
          return { skip: true, useLabelBox: false };
        }
        cur = cur.parentElement;
      }
      if (htmlEl.closest('[aria-hidden="true"], [hidden], [inert]')) {
        return { skip: true, useLabelBox: false };
      }

      const tag = htmlEl.tagName.toLowerCase();
      const inputType = htmlEl.getAttribute('type')?.toLowerCase() ?? '';
      const isCheckOrRadio = tag === 'input' && (inputType === 'checkbox' || inputType === 'radio');

      if (isCheckOrRadio) {
        const label =
          htmlEl.closest('label') ??
          (htmlEl.id ? document.querySelector(`label[for="${CSS.escape(htmlEl.id)}"]`) : null);
        if (label instanceof HTMLElement) {
          let lCur: HTMLElement | null = label;
          let labelHidden = false;
          while (lCur) {
            const lcs = getComputedStyle(lCur);
            if (
              lcs.display === 'none' ||
              lcs.visibility === 'hidden' ||
              parseFloat(lcs.opacity) === 0
            ) {
              labelHidden = true;
              break;
            }
            lCur = lCur.parentElement;
          }
          if (!labelHidden) {
            return { skip: false, useLabelBox: true };
          }
        }
      }

      const cs = getComputedStyle(htmlEl);
      if (
        cs.clip === 'rect(0px, 0px, 0px, 0px)' ||
        cs.clipPath === 'inset(50%)' ||
        (parseFloat(cs.width) <= 1.5 && parseFloat(cs.height) <= 1.5 && cs.overflow === 'hidden')
      ) {
        return { skip: true, useLabelBox: false };
      }
      return { skip: false, useLabelBox: false };
    });
    if (meta.skip) continue;

    let box: { width: number; height: number } | null = null;
    if (meta.useLabelBox) {
      box = await el.evaluate((node) => {
        const label =
          node.closest('label') ??
          (node.id ? document.querySelector(`label[for="${CSS.escape(node.id)}"]`) : null);
        if (!(label instanceof HTMLElement)) return null;
        label.scrollIntoView({ block: 'nearest', inline: 'nearest' });
        const r = label.getBoundingClientRect();
        return { width: r.width, height: r.height };
      });
    } else {
      await el.scrollIntoViewIfNeeded();
      box = await el.boundingBox();
    }
    if (!box) continue;

    if (box.width < minPx - 0.01 || box.height < minPx - 0.01) {
      const desc = await el.evaluate((n) => ({
        tag: n.tagName.toLowerCase(),
        role: n.getAttribute('role') ?? '',
        text: (n.textContent ?? '').trim().slice(0, 50),
        aria: n.getAttribute('aria-label') ?? '',
      }));
      violations.push({
        descriptor: `<${desc.tag} role="${desc.role}" aria-label="${desc.aria}">${desc.text}`,
        width: Number(box.width.toFixed(2)),
        height: Number(box.height.toFixed(2)),
      });
    }
  }
  expect(violations, `Tap targets smaller than ${minPx}x${minPx}px`).toEqual([]);

  const overflow = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    innerWidth: window.innerWidth,
  }));
  expect(overflow.scrollWidth).toBeLessThanOrEqual(overflow.innerWidth);
}

/**
 * Helper 2: Assert zero decorative CSS, Web Animations, SMIL, rAF, non-chart <canvas>,
 * or ambient ASCII/JS animations inside authenticated routes.
 */
export async function assertZeroDecorativeAnimations(page: Page): Promise<void> {
  await page.waitForTimeout(350);

  const runningAnims = await page.evaluate(() => {
    return document
      .getAnimations()
      .filter((anim) => anim.playState === 'running')
      .map((anim) => {
        const timing = anim.effect?.getComputedTiming();
        const target =
          anim.effect && 'target' in anim.effect ? (anim.effect as KeyframeEffect).target : null;
        return {
          type: anim.constructor.name,
          iterations: timing?.iterations ?? 1,
          duration: Number(timing?.duration ?? 0),
          targetTag: target instanceof Element ? target.tagName : 'unknown',
        };
      })
      .filter((a) => a.type === 'CSSAnimation' || a.iterations === Infinity || a.duration > 300);
  });
  expect(runningAnims, 'Auth route must not run decorative or infinite animations').toEqual([]);

  const styleViolations = await page.evaluate(() => {
    const bad: string[] = [];
    document.querySelectorAll('*').forEach((el) => {
      const cs = getComputedStyle(el);
      if (cs.animationName && cs.animationName !== 'none') {
        const activeOrInfinite =
          cs.animationIterationCount === 'infinite' ||
          el.getAnimations().some((a) => a.playState === 'running');
        if (activeOrInfinite) {
          bad.push(`${el.tagName}.${String(el.className)}: animationName=${cs.animationName}`);
        }
      }
    });
    const smilCount = document.querySelectorAll(
      'svg animate, svg animateTransform, svg animateMotion',
    ).length;
    if (smilCount > 0) bad.push(`SMIL animations detected: ${smilCount}`);

    const nonChartCanvases = Array.from(document.querySelectorAll('canvas')).filter(
      (c) => !c.closest('[data-chart], [data-testid*="chart" i], [aria-label*="chart" i]'),
    );
    if (nonChartCanvases.length > 0) {
      bad.push(`Non-chart <canvas> elements detected on auth route: ${nonChartCanvases.length}`);
    }
    return bad;
  });
  expect(
    styleViolations,
    'Auth route must have zero active CSS animations, SMIL, or non-chart canvases',
  ).toEqual([]);

  const rafDiffs = await page.evaluate(
    () =>
      new Promise<string[]>((resolve) => {
        const capture = () => {
          const canvases = Array.from(document.querySelectorAll('canvas')).map((c) => {
            try {
              return c.toDataURL();
            } catch {
              return `${c.width}x${c.height}`;
            }
          });
          const transforms = Array.from(document.querySelectorAll('main *, header *, section *'))
            .filter((el) => !el.closest('svg'))
            .slice(0, 250)
            .map((el) => getComputedStyle(el).transform);
          const svgPaths = Array.from(document.querySelectorAll('svg path'))
            .slice(0, 150)
            .map((p) => p.getAttribute('d') ?? '');
          return { canvases, transforms, svgPaths };
        };

        const snap1 = capture();
        requestAnimationFrame(() => {
          requestAnimationFrame(() => {
            requestAnimationFrame(() => {
              const snap2 = capture();
              const diffs: string[] = [];
              if (snap1.canvases.some((v, idx) => v !== snap2.canvases[idx])) {
                diffs.push('canvas-rAF-mutation');
              }
              if (snap1.transforms.some((v, idx) => v !== snap2.transforms[idx])) {
                diffs.push('transform-rAF-mutation');
              }
              if (snap1.svgPaths.some((v, idx) => v !== snap2.svgPaths[idx])) {
                diffs.push('svg-path-rAF-mutation');
              }
              resolve(diffs);
            });
          });
        });
      }),
  );
  expect(rafDiffs, 'Auth route must have zero requestAnimationFrame visual mutations').toEqual(
    [],
  );

  const textMutations = await page.evaluate(
    () =>
      new Promise<number>((resolve) => {
        let count = 0;
        const obs = new MutationObserver((records) => {
          for (const r of records) {
            if (
              r.type === 'characterData' ||
              (r.type === 'childList' && (r.target as Element).tagName === 'PRE')
            ) {
              count++;
            }
          }
        });
        obs.observe(document.body, { subtree: true, characterData: true, childList: true });
        setTimeout(() => {
          obs.disconnect();
          resolve(count);
        }, 500);
      }),
  );
  expect(textMutations, 'Auth route must have zero ambient DOM/ASCII animation mutations').toBe(0);
}

/**
 * Helper 3: Assert intentional public visual design (slanted columns and/or fluid/ASCII motion)
 * under normal motion, AND strict stoppage under prefers-reduced-motion: reduce.
 */
export async function assertPublicMotionAndReducedMotion(
  page: Page,
  route: '/' | '/how-it-works' | '/pricing',
): Promise<void> {
  await page.emulateMedia({ reducedMotion: 'no-preference' });
  await page.goto(route, { waitUntil: 'networkidle' });

  const normalAudit = await page.evaluate(() => {
    const matchesReduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    const animCount = document.getAnimations().filter((a) => {
      const target = a.effect && 'target' in a.effect ? (a.effect as KeyframeEffect).target : null;
      return !(target instanceof Element && target.closest('svg'));
    }).length;
    const hasCanvas = document.querySelectorAll('canvas').length > 0;
    const hasAsciiPre = Array.from(document.querySelectorAll('pre')).some(
      (p) => (p.textContent ?? '').trim().length >= 10,
    );
    let hasSlantedOrStyledMotion = false;
    document.querySelectorAll('*').forEach((el) => {
      if (el.closest('svg')) return;
      const cs = getComputedStyle(el);
      if (cs.animationName && cs.animationName !== 'none') hasSlantedOrStyledMotion = true;
      if (cs.clipPath && cs.clipPath.includes('polygon')) hasSlantedOrStyledMotion = true;
      if (cs.transform && cs.transform !== 'none' && el.closest('main, header, section')) {
        const m2 = cs.transform.match(/^matrix\(([^)]+)\)$/);
        if (m2) {
          const parts = m2[1].split(',').map((n) => parseFloat(n.trim()));
          if (Math.abs(parts[1] ?? 0) > 0.001 || Math.abs(parts[2] ?? 0) > 0.001) {
            hasSlantedOrStyledMotion = true;
          }
        } else if (cs.transform.startsWith('matrix3d(')) {
          hasSlantedOrStyledMotion = true;
        }
      }
    });
    return {
      matchesReduce,
      hasVisualTreatment: animCount > 0 || hasCanvas || hasAsciiPre || hasSlantedOrStyledMotion,
    };
  });
  expect(normalAudit.matchesReduce).toBe(false);
  expect(
    normalAudit.hasVisualTreatment,
    `Public route ${route} lacks slanted/fluid/ASCII visual treatment`,
  ).toBe(true);

  await page.emulateMedia({ reducedMotion: 'reduce' });
  await page.reload({ waitUntil: 'networkidle' });
  await page.waitForTimeout(250);

  const reducedAudit = await page.evaluate(() => {
    const matchesReduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    const activeInfinite = document.getAnimations().filter((a) => {
      const t = a.effect?.getComputedTiming();
      return (
        a.playState === 'running' &&
        (t?.iterations === Infinity || Number(t?.duration ?? 0) > 50)
      );
    }).length;
    const longCssAnim: string[] = [];
    document.querySelectorAll('*').forEach((el) => {
      const cs = getComputedStyle(el);
      if (cs.animationName && cs.animationName !== 'none') {
        const isRunningOrInf =
          cs.animationIterationCount === 'infinite' ||
          el.getAnimations().some((a) => a.playState === 'running');
        const durMs =
          parseFloat(cs.animationDuration) * (cs.animationDuration.endsWith('ms') ? 1 : 1000);
        if (isRunningOrInf && (durMs > 20 || cs.animationIterationCount === 'infinite')) {
          longCssAnim.push(`${el.tagName}: ${cs.animationName} (${cs.animationDuration})`);
        }
      }
    });
    return { matchesReduce, activeInfinite, longCssAnim };
  });
  expect(reducedAudit.matchesReduce).toBe(true);
  expect(
    reducedAudit.activeInfinite,
    `Infinite animations still running under reduced-motion on ${route}`,
  ).toBe(0);
  expect(
    reducedAudit.longCssAnim,
    `CSS animations active under reduced-motion on ${route}`,
  ).toEqual([]);

  const reducedRafDiffs = await page.evaluate(
    () =>
      new Promise<string[]>((resolve) => {
        const capture = () => ({
          canvases: Array.from(document.querySelectorAll('canvas')).map((c) => {
            try {
              return c.toDataURL();
            } catch {
              return `${c.width}x${c.height}`;
            }
          }),
          transforms: Array.from(document.querySelectorAll('main *, header *, section *'))
            .filter((el) => !el.closest('svg'))
            .slice(0, 250)
            .map((el) => getComputedStyle(el).transform),
        });
        const s1 = capture();
        requestAnimationFrame(() => {
          requestAnimationFrame(() => {
            requestAnimationFrame(() => {
              const s2 = capture();
              const diffs: string[] = [];
              if (s1.canvases.some((v, idx) => v !== s2.canvases[idx])) diffs.push('canvas-rAF');
              if (s1.transforms.some((v, idx) => v !== s2.transforms[idx])) {
                diffs.push('transform-rAF');
              }
              resolve(diffs);
            });
          });
        });
      }),
  );
  expect(
    reducedRafDiffs,
    `rAF motion continued under reduced-motion on ${route}`,
  ).toEqual([]);

  const reducedMutations = await page.evaluate(
    () =>
      new Promise<number>((resolve) => {
        let count = 0;
        const obs = new MutationObserver((records) => {
          for (const r of records) {
            if (
              r.type === 'characterData' ||
              (r.type === 'childList' && (r.target as Element).tagName === 'PRE')
            ) {
              count++;
            }
          }
        });
        obs.observe(document.body, { subtree: true, characterData: true, childList: true });
        setTimeout(() => {
          obs.disconnect();
          resolve(count);
        }, 500);
      }),
  );
  expect(
    reducedMutations,
    `Ambient ASCII/DOM mutations continued under reduced-motion on ${route}`,
  ).toBe(0);

  await page.emulateMedia({ reducedMotion: 'no-preference' });
}

/**
 * Helper 4: Verify Visx SVG quantile fan chart (P10-P90 bands, P50/actuals lines, axes, zero NaN, non-stock).
 */
export async function assertVisxFanChart(
  page: Page,
  options: { requireLastWeekLabel?: boolean; containerSelector?: string } = {},
): Promise<{ pathSignature: string }> {
  const root = options.containerSelector
    ? page.locator(options.containerSelector).first()
    : page.locator('main').first();
  await expect(root).toBeVisible();

  const stockChartImgs = await root
    .locator('img[alt*="chart" i], img[alt*="forecast" i], img[src*="unsplash" i], img[src*="pexels" i]')
    .count();
  expect(stockChartImgs, 'Chart must be SVG primitives via Visx, not a stock <img>').toBe(0);

  const analysis = await root.evaluate((container, opts) => {
    const svgs = Array.from(container.querySelectorAll('svg')).filter((svg) => {
      const r = svg.getBoundingClientRect();
      return r.width >= 200 && r.height >= 120;
    });
    if (svgs.length === 0) return { ok: false, reason: 'No chart <svg> >= 200x120px found' };

    const svg = svgs[0];
    const shapes = Array.from(svg.querySelectorAll('path, polygon'));
    let filledBandCount = 0;
    let strokedSeriesCount = 0;
    let hasNaNPath = false;
    const dValues: string[] = [];

    for (const shape of shapes) {
      const cs = getComputedStyle(shape);
      const r = shape.getBoundingClientRect();
      const d = shape.getAttribute('d') ?? shape.getAttribute('points') ?? '';
      if (/NaN|undefined/i.test(d)) hasNaNPath = true;
      if (d.length > 20) dValues.push(d.slice(0, 80));

      const hasVisibleFill =
        cs.fill && cs.fill !== 'none' && cs.fill !== 'transparent' && cs.fill !== 'rgba(0, 0, 0, 0)';
      const hasVisibleStroke = cs.stroke && cs.stroke !== 'none' && cs.stroke !== 'transparent';

      if (hasVisibleFill && r.width > 80 && r.height >= 0 && d.length > 20) filledBandCount++;
      if (hasVisibleStroke && r.width > 80 && d.length > 20) strokedSeriesCount++;
    }

    const svgTexts = Array.from(svg.querySelectorAll('text'))
      .map((t) => (t.textContent ?? '').trim())
      .filter(Boolean);

    const regionText = (container.textContent ?? '').toUpperCase();
    const hasP10 = regionText.includes('P10');
    const hasP50 = regionText.includes('P50');
    const hasP90 = regionText.includes('P90');
    const hasComparison = opts.requireLastWeekLabel
      ? regionText.includes('LAST WEEK') || regionText.includes('ACTUAL')
      : regionText.includes('ACTUAL') || regionText.includes('FORECAST');

    return {
      ok:
        !hasNaNPath &&
        filledBandCount >= 1 &&
        strokedSeriesCount >= 1 &&
        svgTexts.length >= 4 &&
        hasP10 &&
        hasP50 &&
        hasP90 &&
        hasComparison,
      hasNaNPath,
      filledBandCount,
      strokedSeriesCount,
      svgTextCount: svgTexts.length,
      hasP10,
      hasP50,
      hasP90,
      hasComparison,
      pathSignature: dValues.join('|'),
    };
  }, options);

  expect(analysis.ok, `Visx fan chart check failed: ${JSON.stringify(analysis)}`).toBe(true);
  return { pathSignature: (analysis as { pathSignature: string }).pathSignature };
}

/**
 * Helper 5: Verify TanStack Table virtualisation, column sorting, and sticky/pinned leading column.
 */
export async function assertTanStackGridCapabilities(
  page: Page,
  options: { expectVirtualSubsetMinTotal?: number } = {},
): Promise<void> {
  const table = page.locator('main table, main [role="table"]').first();
  await expect(table).toBeVisible();

  const headerCount = await table.locator('th, [role="columnheader"]').count();
  expect(headerCount).toBeGreaterThanOrEqual(3);

  const rowLocator = table.locator('tbody tr, [role="rowgroup"] [role="row"]');
  const initialRenderedRows = await rowLocator.count();
  expect(initialRenderedRows).toBeGreaterThan(0);

  if (options.expectVirtualSubsetMinTotal) {
    expect(
      initialRenderedRows,
      `Expected virtualised DOM slice strictly smaller than ${options.expectVirtualSubsetMinTotal} rows`,
    ).toBeLessThan(options.expectVirtualSubsetMinTotal);
  }

  // 1. Vertical scroll / virtualisation window shift (scoped strictly inside <main>)
  const vScrollResult = await table.evaluate((tbl) => {
    let el: HTMLElement | null = tbl.parentElement;
    while (el && el !== document.body && el !== document.documentElement && el.closest('main')) {
      if (el.scrollHeight > el.clientHeight + 2) break;
      el = el.parentElement;
    }
    const validScroller =
      el &&
      el !== document.body &&
      el !== document.documentElement &&
      el.closest('main') !== null &&
      el.scrollHeight > el.clientHeight + 2
        ? el
        : null;
    if (!validScroller) return { scrollable: false };
    const firstBefore =
      tbl.querySelector('tbody tr, [role="rowgroup"] [role="row"]')?.textContent ?? '';
    validScroller.scrollTop = Math.floor((validScroller.scrollHeight - validScroller.clientHeight) * 0.6);
    validScroller.dispatchEvent(new Event('scroll', { bubbles: true }));
    return { scrollable: true, firstBefore };
  });

  if (options.expectVirtualSubsetMinTotal) {
    expect(
      vScrollResult.scrollable,
      'Expected an internal vertical scroll container inside <main> for virtualised table',
    ).toBe(true);
  }

  if (vScrollResult.scrollable) {
    await page.waitForTimeout(150);
    const firstAfter = await rowLocator.first().textContent();
    expect(firstAfter).not.toEqual(vScrollResult.firstBefore);
    await table.evaluate((tbl) => {
      let el: HTMLElement | null = tbl.parentElement;
      while (el && el !== document.body && el !== document.documentElement && el.closest('main')) {
        if (el.scrollHeight > el.clientHeight + 2) {
          el.scrollTop = 0;
          break;
        }
        el = el.parentElement;
      }
    });
    await page.waitForTimeout(100);
  }

  // 2. Column sort toggle (pick a column with distinct visible cell values)
  const sortIndex = await table.evaluate((tbl) => {
    const headers = Array.from(tbl.querySelectorAll('thead th, [role="columnheader"]'));
    const rows = Array.from(tbl.querySelectorAll('tbody tr, [role="rowgroup"] [role="row"]'));
    for (let idx = 0; idx < headers.length; idx++) {
      const h = headers[idx];
      const hasTrigger = h.querySelector('button') !== null || h.hasAttribute('aria-sort');
      if (!hasTrigger) continue;
      const vals = new Set(
        rows
          .map((r) => (r.children[idx]?.textContent ?? '').trim())
          .filter((v) => v.length > 0),
      );
      if (vals.size >= 2) return idx;
    }
    return headers.findIndex((h) => h.querySelector('button') !== null || h.hasAttribute('aria-sort'));
  });
  expect(sortIndex, 'Expected at least one sortable column header').toBeGreaterThanOrEqual(0);

  const headerCell = table.locator('thead th, [role="columnheader"]').nth(sortIndex);
  const sortButton = headerCell.locator('button').first();
  const sortTrigger = (await sortButton.count()) > 0 ? sortButton : headerCell;

  const snapRows = async () =>
    rowLocator.evaluateAll((rows) =>
      rows
        .slice(0, 10)
        .map((r) => (r.textContent ?? '').trim())
        .join('||'),
    );

  const ariaBefore = await headerCell.getAttribute('aria-sort');
  const snapBefore = await snapRows();
  await sortTrigger.click();
  await page.waitForTimeout(150);
  const ariaAfter1 = await headerCell.getAttribute('aria-sort');
  const snapAfter1 = await snapRows();
  await sortTrigger.click();
  await page.waitForTimeout(150);
  const ariaAfter2 = await headerCell.getAttribute('aria-sort');
  const snapAfter2 = await snapRows();
  expect(
    snapAfter1 !== snapBefore ||
      snapAfter2 !== snapAfter1 ||
      ariaAfter1 !== ariaBefore ||
      ariaAfter2 !== ariaAfter1,
    'Clicking sortable header twice must change row ordering or aria-sort state',
  ).toBe(true);

  // 3. Pinned leading column stability under horizontal scroll (both thead th & tbody td)
  const origViewport = page.viewportSize();
  try {
    const findHScroller = () =>
      table.evaluate((tbl) => {
        let el: HTMLElement | null = tbl.parentElement;
        while (el && el !== document.body && el !== document.documentElement && el.closest('main')) {
          if (el.scrollWidth > el.clientWidth + 2) return true;
          el = el.parentElement;
        }
        return false;
      });

    if (!(await findHScroller())) {
      await page.setViewportSize({ width: 640, height: origViewport?.height ?? 800 });
      await page.waitForTimeout(150);
    }
    if (!(await findHScroller())) {
      await page.setViewportSize({ width: 375, height: origViewport?.height ?? 800 });
      await page.waitForTimeout(150);
    }

    const hPinAudit = await table.evaluate((tbl) => {
      let scroller: HTMLElement | null = tbl.parentElement;
      while (
        scroller &&
        scroller !== document.body &&
        scroller !== document.documentElement &&
        scroller.closest('main')
      ) {
        if (scroller.scrollWidth > scroller.clientWidth + 2) break;
        scroller = scroller.parentElement;
      }
      const validScroller =
        scroller &&
        scroller !== document.body &&
        scroller !== document.documentElement &&
        scroller.closest('main') !== null &&
        scroller.scrollWidth > scroller.clientWidth + 2
          ? scroller
          : null;

      const headerFirst = tbl.querySelector(
        'thead th:first-child, [role="columnheader"]:first-child',
      ) as HTMLElement | null;
      const bodyFirst = tbl.querySelector(
        'tbody tr:first-child td:first-child, [role="rowgroup"] [role="row"]:first-child [role="cell"]:first-child',
      ) as HTMLElement | null;
      const unpinned = tbl.querySelector(
        'tbody tr:first-child td:last-child, [role="rowgroup"] [role="row"]:first-child [role="cell"]:last-child',
      ) as HTMLElement | null;

      if (!validScroller || !headerFirst || !bodyFirst || !unpinned) {
        return { ok: false, reason: 'Missing internal horizontal scroller or header/body/unpinned cells' };
      }

      const headerPos = getComputedStyle(headerFirst).position;
      const bodyPos = getComputedStyle(bodyFirst).position;
      const beforeHeaderLeft = headerFirst.getBoundingClientRect().left;
      const beforeBodyLeft = bodyFirst.getBoundingClientRect().left;
      const beforeUnpinnedLeft = unpinned.getBoundingClientRect().left;

      const maxScroll = validScroller.scrollWidth - validScroller.clientWidth;
      const targetScroll = Math.min(240, maxScroll);
      validScroller.scrollLeft = targetScroll;
      validScroller.dispatchEvent(new Event('scroll', { bubbles: true }));

      const afterHeaderLeft = headerFirst.getBoundingClientRect().left;
      const afterBodyLeft = bodyFirst.getBoundingClientRect().left;
      const afterUnpinnedLeft = unpinned.getBoundingClientRect().left;
      const minUnpinnedShift = Math.min(20, Math.max(5, targetScroll * 0.5));

      return {
        ok:
          headerPos === 'sticky' &&
          bodyPos === 'sticky' &&
          Math.abs(afterHeaderLeft - beforeHeaderLeft) <= 1.5 &&
          Math.abs(afterBodyLeft - beforeBodyLeft) <= 1.5 &&
          afterUnpinnedLeft < beforeUnpinnedLeft - minUnpinnedShift,
        headerPos,
        bodyPos,
        headerDelta: afterHeaderLeft - beforeHeaderLeft,
        bodyDelta: afterBodyLeft - beforeBodyLeft,
        unpinnedDelta: afterUnpinnedLeft - beforeUnpinnedLeft,
      };
    });

    expect(hPinAudit.ok, `TanStack pinned column check failed: ${JSON.stringify(hPinAudit)}`).toBe(
      true,
    );
  } finally {
    if (origViewport) {
      await page.setViewportSize(origViewport);
    }
  }
}

/**
 * Helper 6: Warm up Service Worker on /today, confirm controller + cached /assets/ chunks, then go offline.
 */
export async function ensureOfflineReadyAndGoOffline(
  page: Page,
  context: BrowserContext,
): Promise<void> {
  await page.evaluate(async () => {
    if (!('serviceWorker' in navigator)) {
      throw new Error('navigator.serviceWorker is unavailable');
    }
    const reg = await navigator.serviceWorker.ready;
    if (!reg.active) {
      throw new Error('Service Worker did not activate');
    }
  });

  await page.reload({ waitUntil: 'networkidle' });
  const swCheck = await page.evaluate(async () => {
    const hasController = navigator.serviceWorker.controller !== null;
    const cacheNames = 'caches' in window ? await caches.keys() : [];
    const cachedUrls: string[] = [];
    for (const name of cacheNames) {
      const cache = await caches.open(name);
      const reqs = await cache.keys();
      for (const r of reqs) cachedUrls.push(r.url);
    }
    const hasCachedAssets = cachedUrls.some((u) => /\/assets\/.*\.(js|css)/i.test(u));
    return { hasController, cacheNames, hasCachedAssets };
  });

  expect(swCheck.hasController, 'Service Worker must control client after warmup reload').toBe(true);
  expect(
    swCheck.cacheNames.length,
    'Expected CacheStorage precache populated after SW warmup',
  ).toBeGreaterThan(0);
  expect(
    swCheck.hasCachedAssets,
    'Expected hashed /assets/*.js or .css entries in CacheStorage',
  ).toBe(true);

  await context.setOffline(true);
}
