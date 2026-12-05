import * as Dialog from "@radix-ui/react-dialog";
import { Slot } from "@radix-ui/react-slot";
import { X } from "lucide-react";
import type { ButtonHTMLAttributes, ReactNode, TextareaHTMLAttributes } from "react";

export function Button({ asChild, variant = "secondary", className = "", ...props }:
  ButtonHTMLAttributes<HTMLButtonElement> & { asChild?: boolean; variant?: "primary" | "secondary" | "ghost" }) {
  const Component = asChild ? Slot : "button";
  return <Component className={`button button--${variant} ${className}`} {...props} />;
}

export function WrappingInput({ onValueChange, ...props }: Omit<TextareaHTMLAttributes<HTMLTextAreaElement>,
  "rows" | "onChange" | "onKeyDown"> & { onValueChange: (value: string) => void }) {
  return <textarea {...props} rows={1}
    onChange={event => onValueChange(event.currentTarget.value.replace(/[\r\n]/g, ""))}
    onKeyDown={event => {
      if (event.key !== "Enter" || event.nativeEvent.isComposing) return;
      event.preventDefault();
      event.currentTarget.form?.requestSubmit();
    }} />;
}

export function Modal({ open, onOpenChange, title, description, actions, children, side = false, className = "" }: {
  open: boolean; onOpenChange: (open: boolean) => void; title: string;
  description?: string; actions?: ReactNode; children: ReactNode; side?: boolean; className?: string;
}) {
  return <Dialog.Root open={open} onOpenChange={onOpenChange}>
    <Dialog.Portal>
      <Dialog.Overlay className="dialog-overlay" />
      <Dialog.Content className={`dialog-content ${side ? "dialog-content--side" : ""} ${className}`}
        {...(description ? {} : { "aria-describedby": undefined })}>
        <header className="dialog-heading">
          <Dialog.Title>{title}</Dialog.Title>
          {actions}
          <Dialog.Close asChild><Button variant="ghost" className="icon-button" aria-label="关闭"><X size={18} /></Button></Dialog.Close>
        </header>
        {description && <Dialog.Description className="dialog-description">{description}</Dialog.Description>}
        {children}
      </Dialog.Content>
    </Dialog.Portal>
  </Dialog.Root>;
}
