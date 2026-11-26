import type * as React from 'react';
import { cn } from '@/lib/utils';

export interface SlantedSectionProps extends React.ComponentProps<'section'> {
  variant?: 'dark' | 'marble' | 'pandan';
  slantDirection?: 'top-right' | 'top-left' | 'flat-top';
}

const SLANT_CLIP_MAP: Record<NonNullable<SlantedSectionProps['slantDirection']>, string> = {
  'top-right': 'polygon(0 0, 100% 2.5vw, 100% 100%, 0 calc(100% - 2.5vw))',
  'top-left': 'polygon(0 2.5vw, 100% 0, 100% calc(100% - 2.5vw), 0 100%)',
  'flat-top': 'polygon(0 0, 100% 0, 100% 100%, 0 calc(100% - 2.5vw))',
};

/**
 * Bike Bear-inspired diagonal section geometry for public pages.
 * Uses `padding-block: clamp(3rem, 5vw, 5.5rem)` so inner level `0deg` containers never clip.
 */
export function SlantedSection({
  variant = 'marble',
  slantDirection = 'top-right',
  className,
  children,
  style,
  ...props
}: SlantedSectionProps) {
  const variantClasses =
    variant === 'dark'
      ? 'bg-kopi text-marble'
      : variant === 'pandan'
        ? 'bg-pandan text-marble'
        : 'bg-marble text-kopi';

  return (
    <section
      data-slot="slanted-section"
      className={cn('relative overflow-hidden', variantClasses, className)}
      style={{
        clipPath: SLANT_CLIP_MAP[slantDirection],
        paddingBlock: 'clamp(3rem, 5vw, 5.5rem)',
        ...style,
      }}
      {...props}
    >
      <div className="relative z-10 mx-auto w-full max-w-7xl px-4 sm:px-6 lg:px-8">
        {children}
      </div>
    </section>
  );
}
