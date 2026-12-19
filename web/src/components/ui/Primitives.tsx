import { useEffect, type ButtonHTMLAttributes, type ReactNode } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { X } from "lucide-react";
import { cn } from "@/lib/utils";

/* ---------------- Button ---------------- */
interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: "primary" | "secondary" | "ghost" | "danger" | "outline";
  size?: "xs" | "sm" | "md" | "lg";
}

export function Button({
  variant = "primary",
  size = "md",
  className,
  ...props
}: ButtonProps) {
  return (
    <button
      {...props}
      className={cn(
        "inline-flex items-center justify-center gap-1.5 font-medium rounded-xl transition-all duration-150 disabled:opacity-50 disabled:cursor-not-allowed focus:outline-none focus-visible:ring-2 focus-visible:ring-brand/40",
        size === "xs" && "px-2.5 py-1 text-xs",
        size === "sm" && "px-3 py-1.5 text-xs",
        size === "md" && "px-4 py-2 text-sm",
        size === "lg" && "px-5 py-2.5 text-sm",
        variant === "primary" &&
          "bg-brand text-white hover:bg-emerald-700 shadow-sm",
        variant === "secondary" &&
          "bg-brand-soft text-brand border border-brand/20 hover:bg-emerald-100/80",
        variant === "outline" &&
          "bg-surface text-ink-primary border border-hairline hover:bg-subtle",
        variant === "ghost" &&
          "text-ink-secondary hover:text-ink-primary hover:bg-subtle",
        variant === "danger" &&
          "bg-red-600 text-white hover:bg-red-700 shadow-sm",
        className,
      )}
    />
  );
}

/* ---------------- Switch ---------------- */
export function Switch({
  checked,
  onCheckedChange,
  label,
  disabled,
  className,
}: {
  checked: boolean;
  onCheckedChange: (checked: boolean) => void;
  label?: string;
  disabled?: boolean;
  className?: string;
}) {
  return (
    <label
      className={cn(
        "inline-flex items-center gap-2 cursor-pointer select-none",
        disabled && "opacity-50 cursor-not-allowed",
        className,
      )}
    >
      <button
        type="button"
        role="switch"
        aria-checked={checked}
        disabled={disabled}
        onClick={() => onCheckedChange(!checked)}
        className={cn(
          "relative inline-flex h-5 w-9 shrink-0 items-center rounded-full border transition-colors",
          checked
            ? "bg-brand border-brand"
            : "bg-subtle border-hairline",
        )}
      >
        <span
          className={cn(
            "inline-block h-3.5 w-3.5 rounded-full bg-white shadow transition-transform",
            checked ? "translate-x-4" : "translate-x-0.5",
          )}
        />
      </button>
      {label ? <span className="text-xs text-ink-secondary">{label}</span> : null}
    </label>
  );
}

/* ---------------- Segmented Tabs with layoutId ---------------- */
export interface TabItem<T extends string> {
  value: T;
  label: string;
  icon?: ReactNode;
  badge?: number | string;
}

export function SegmentedTabs<T extends string>({
  items,
  value,
  onChange,
  layoutGroup,
  size = "md",
  className,
}: {
  items: TabItem<T>[];
  value: T;
  onChange: (val: T) => void;
  layoutGroup: string;
  size?: "sm" | "md";
  className?: string;
}) {
  return (
    <div
      role="tablist"
      className={cn(
        "inline-flex items-center p-1 rounded-xl bg-subtle border border-hairline gap-0.5",
        className,
      )}
    >
      {items.map((item) => {
        const active = item.value === value;
        return (
          <button
            key={item.value}
            type="button"
            role="tab"
            aria-selected={active}
            onClick={() => onChange(item.value)}
            className={cn(
              "relative z-10 inline-flex items-center gap-1.5 rounded-lg font-medium transition-colors whitespace-nowrap",
              size === "sm" ? "px-2.5 py-1 text-xs" : "px-3.5 py-1.5 text-xs sm:text-sm",
              active ? "text-ink-primary" : "text-ink-secondary hover:text-ink-primary",
            )}
          >
            {active ? (
              <motion.span
                layoutId={layoutGroup}
                transition={{ type: "spring", stiffness: 420, damping: 32 }}
                className="absolute inset-0 -z-10 rounded-lg bg-surface border border-hairline shadow-sm"
              />
            ) : null}
            {item.icon}
            <span>{item.label}</span>
            {item.badge !== undefined ? (
              <span
                className={cn(
                  "px-1.5 py-0.2 rounded-full text-[10px] font-semibold tabular-nums",
                  active
                    ? "bg-brand-soft text-brand"
                    : "bg-surface/80 text-ink-secondary",
                )}
              >
                {item.badge}
              </span>
            ) : null}
          </button>
        );
      })}
    </div>
  );
}

/* ---------------- Modal Dialog ---------------- */
export function Dialog({
  open,
  onClose,
  title,
  description,
  children,
  closeDisabled = false,
  maxWidth = "max-w-lg",
}: {
  open: boolean;
  onClose: () => void;
  title: string;
  description?: string;
  children: ReactNode;
  closeDisabled?: boolean;
  maxWidth?: string;
}) {
  useEffect(() => {
    if (!open || closeDisabled) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose, closeDisabled]);

  return (
    <AnimatePresence>
      {open ? (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center p-4"
          role="dialog"
          aria-modal="true"
          aria-label={title}
        >
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            onClick={closeDisabled ? undefined : onClose}
            className="fixed inset-0 bg-ink-primary/35 backdrop-blur-[2px]"
          />
          <motion.div
            initial={{ opacity: 0, scale: 0.96, y: 8 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.96, y: 8 }}
            transition={{ duration: 0.18 }}
            className={cn(
              "relative z-10 w-full rounded-2xl bg-surface border border-hairline shadow-xl overflow-hidden",
              maxWidth,
            )}
          >
            <div className="flex items-start justify-between px-5 py-4 border-b border-hairline">
              <div>
                <h3 className="text-base font-semibold text-ink-primary">{title}</h3>
                {description ? (
                  <p className="text-xs text-ink-secondary mt-0.5">{description}</p>
                ) : null}
              </div>
              <button
                type="button"
                onClick={onClose}
                disabled={closeDisabled}
                aria-label="关闭"
                className="p-1 rounded-lg text-ink-secondary hover:text-ink-primary hover:bg-subtle"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <div className="p-5 max-h-[80vh] overflow-y-auto">{children}</div>
          </motion.div>
        </div>
      ) : null}
    </AnimatePresence>
  );
}

/* ---------------- Slide-over Sheet / Drawer ---------------- */
export function Sheet({
  open,
  onClose,
  title,
  description,
  children,
  widthClass = "w-full max-w-md",
}: {
  open: boolean;
  onClose: () => void;
  title: string;
  description?: string;
  children: ReactNode;
  widthClass?: string;
}) {
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  return (
    <AnimatePresence>
      {open ? (
        <div
          className="fixed inset-0 z-50 flex justify-end"
          role="dialog"
          aria-modal="true"
          aria-label={title}
        >
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            onClick={onClose}
            className="fixed inset-0 bg-ink-primary/30 backdrop-blur-[2px]"
          />
          <motion.aside
            initial={{ x: "100%" }}
            animate={{ x: 0 }}
            exit={{ x: "100%" }}
            transition={{ type: "spring", stiffness: 360, damping: 36 }}
            className={cn(
              "relative z-10 h-full bg-surface border-l border-hairline shadow-2xl flex flex-col",
              widthClass,
            )}
          >
            <div className="flex items-start justify-between px-5 py-4 border-b border-hairline shrink-0">
              <div>
                <h3 className="text-base font-semibold text-ink-primary">{title}</h3>
                {description ? (
                  <p className="text-xs text-ink-secondary mt-0.5">{description}</p>
                ) : null}
              </div>
              <button
                type="button"
                onClick={onClose}
                aria-label="关闭抽屉"
                className="p-1.5 rounded-lg text-ink-secondary hover:text-ink-primary hover:bg-subtle"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <div className="flex-1 overflow-y-auto p-5">{children}</div>
          </motion.aside>
        </div>
      ) : null}
    </AnimatePresence>
  );
}
