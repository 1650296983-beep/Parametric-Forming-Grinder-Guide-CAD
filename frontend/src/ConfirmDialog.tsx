import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { AlertTriangle, Loader2 } from "lucide-react";

export function ConfirmDialog({
  open,
  title,
  description,
  confirmLabel = "确认",
  cancelLabel = "取消",
  tone = "danger",
  busy = false,
  onConfirm,
  onClose,
}: {
  open: boolean;
  title: string;
  description?: ReactNode;
  confirmLabel?: string;
  cancelLabel?: string;
  tone?: "danger" | "primary";
  busy?: boolean;
  onConfirm: () => void | Promise<void>;
  onClose: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const cancelButton = useRef<HTMLButtonElement>(null);
  const [submitting, setSubmitting] = useState(false);
  const titleId = useId();
  const descriptionId = useId();
  const effectiveBusy = busy || submitting;

  useEffect(() => {
    const node = dialog.current;
    if (!node) return;
    if (open && !node.open) {
      setSubmitting(false);
      node.showModal();
      requestAnimationFrame(() => cancelButton.current?.focus());
    }
    if (!open && node.open) {
      setSubmitting(false);
      node.close();
    }
  }, [open]);

  const handleConfirm = async () => {
    if (effectiveBusy) return;
    setSubmitting(true);
    try {
      await onConfirm();
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <dialog
      ref={dialog}
      className="confirm-dialog"
      aria-labelledby={titleId}
      aria-describedby={description ? descriptionId : undefined}
      onCancel={(event) => {
        event.preventDefault();
        if (!effectiveBusy) onClose();
      }}
      onClick={(event) => {
        if (event.target === event.currentTarget && !effectiveBusy) onClose();
      }}
    >
      <div className="confirm-body">
        {tone === "danger" && (
          <span className="confirm-icon" aria-hidden="true">
            <AlertTriangle size={20} />
          </span>
        )}
        <div>
          <h2 id={titleId}>{title}</h2>
          {description && <div id={descriptionId}>{description}</div>}
        </div>
      </div>
      <div className="confirm-actions">
        <button
          ref={cancelButton}
          type="button"
          className="button secondary"
          disabled={effectiveBusy}
          onClick={onClose}
        >
          {cancelLabel}
        </button>
        <button
          type="button"
          className={`button ${tone === "danger" ? "danger" : "primary"}`}
          disabled={effectiveBusy}
          onClick={() => void handleConfirm()}
        >
          {effectiveBusy && <Loader2 className="spin" size={14} aria-hidden="true" />}
          {effectiveBusy ? "处理中…" : confirmLabel}
        </button>
      </div>
    </dialog>
  );
}
