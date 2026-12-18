import { useRef, useState } from "react";

export function useClinicalSave(failureMessage: string) {
  const pending = useRef(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  const save = async (write: () => Promise<void>) => {
    if (pending.current) return false;
    pending.current = true;
    setSaving(true);
    setError("");
    try {
      await write();
      return true;
    } catch {
      setError(failureMessage);
      return false;
    } finally {
      pending.current = false;
      setSaving(false);
    }
  };

  return { saving, error, setError, save };
}
