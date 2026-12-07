import * as PopoverPrimitive from "@radix-ui/react-popover"
import type { ComponentProps } from "react"
import { cn } from "@/lib/utils"

export const Popover = PopoverPrimitive.Root
export const PopoverTrigger = PopoverPrimitive.Trigger
export function PopoverContent({
  className,
  ...props
}: ComponentProps<typeof PopoverPrimitive.Content>) {
  return (
    <PopoverPrimitive.Portal>
      <PopoverPrimitive.Content
        className={cn(
          "z-50 mt-2 w-(--radix-popover-trigger-width) rounded-md border border-void-700 bg-void-950 text-parchment shadow-lg",
          className,
        )}
        {...props}
      />
    </PopoverPrimitive.Portal>
  )
}
