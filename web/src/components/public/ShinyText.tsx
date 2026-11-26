import type * as React from 'react';
import { cn } from '@/lib/utils';

export interface ShinyTextProps extends React.ComponentProps<'span'> {
  text: string;
}

/**
 * React Bits #2/2 (Public Pages Only):
 * Pure CSS sheen anchored to Marble Kopitiam (#F6F2E9) on Kopi Kaw (#1E1714).
 * Restores solid #F6F2E9 under `@media (prefers-reduced-motion: reduce)`.
 */
export function ShinyText({ text, className, ...props }: ShinyTextProps) {
  return (
    <span
      data-slot="public-shiny-text"
      className={cn('sisa-shiny-text font-tabular font-semibold tracking-wide', className)}
      {...props}
    >
      {text}
    </span>
  );
}
