import * as SliderPrimitive from "@radix-ui/react-slider";
import * as React from "react";

import { cn } from "@/lib/utils";

/**
 * Radix slider that also works "controlled by the server": callers may pass `value` and
 * only `onValueCommit`. The thumb follows the finger from a local draft (Radix would
 * otherwise keep it pinned to `value` and, seeing no change, never commit), and the
 * draft is dropped once `value` changes to what the server saved.
 */
const Slider = React.forwardRef<React.ElementRef<typeof SliderPrimitive.Root>, React.ComponentPropsWithoutRef<typeof SliderPrimitive.Root>>(
  ({ className, value, onValueChange, onValueCommit, ...props }, ref) => {
    const [draft, setDraft] = React.useState<number[] | null>(null);
    const sliding = React.useRef(false);
    const key = value ? value.join(",") : "";
    // A refresh arriving mid-drag must not yank the thumb from under the finger.
    React.useEffect(() => {
      if (!sliding.current) setDraft(null);
    }, [key]);
    return (
      <SliderPrimitive.Root
        ref={ref}
        className={cn("relative flex h-11 w-full touch-none select-none items-center", className)}
        value={value ? (draft ?? value) : undefined}
        onValueChange={(v) => {
          sliding.current = true;
          if (value) setDraft(v);
          onValueChange?.(v);
        }}
        onValueCommit={(v) => {
          sliding.current = false;
          onValueCommit?.(v);
        }}
        onPointerUp={() => {
          sliding.current = false;
        }}
        {...props}
      >
        <SliderPrimitive.Track className="relative h-1.5 w-full grow overflow-hidden rounded-full bg-secondary">
          <SliderPrimitive.Range className="absolute h-full bg-primary" />
        </SliderPrimitive.Track>
        <SliderPrimitive.Thumb className="block h-5 w-5 rounded-full bg-white shadow-md ring-offset-background transition-transform focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring active:scale-110 disabled:pointer-events-none" />
      </SliderPrimitive.Root>
    );
  },
);
Slider.displayName = SliderPrimitive.Root.displayName;

export { Slider };
