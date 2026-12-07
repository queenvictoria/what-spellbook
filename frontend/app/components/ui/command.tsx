import { Command as CommandPrimitive } from "cmdk"
import type { ComponentProps } from "react"
import { cn } from "@/lib/utils"

export function Command({
  className,
  ...props
}: ComponentProps<typeof CommandPrimitive>) {
  return (
    <CommandPrimitive
      className={cn("flex w-full flex-col overflow-hidden", className)}
      {...props}
    />
  )
}

export function CommandInput({
  className,
  ...props
}: ComponentProps<typeof CommandPrimitive.Input>) {
  return (
    <CommandPrimitive.Input
      className={cn(
        "h-8 border-b border-void-700 px-2 py-1 text-sm outline-none placeholder:text-parchment/50",
        className,
      )}
      {...props}
    />
  )
}
export const CommandList = CommandPrimitive.List
export const CommandEmpty = CommandPrimitive.Empty
export const CommandGroup = CommandPrimitive.Group
export function CommandItem({
  className,
  ...props
}: ComponentProps<typeof CommandPrimitive.Item>) {
  return (
    <CommandPrimitive.Item
      className={cn(
        "cursor-pointer border-b last:border-0 border-void-800 flex gap-2 items-stretch p-2 text-xs outline-none hover:bg-void-800 aria-selected:bg-void-800",
        className,
      )}
      {...props}
    />
  )
}
