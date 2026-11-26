import type * as React from 'react';
import { cn } from '@/lib/utils';

export function Input({
  className,
  type,
  ...props
}: React.ComponentProps<'input'>) {
  return (
    <input
      data-slot="input"
      type={type}
      className={cn(
        'flex h-11 w-full rounded-lg border border-kopi/25 bg-porcelain px-3 py-2 text-sm text-kopi placeholder:text-pass focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-pandan disabled:cursor-not-allowed disabled:opacity-50',
        className,
      )}
      {...props}
    />
  );
}
