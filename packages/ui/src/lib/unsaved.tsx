import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useId,
  useMemo,
  useRef,
  type ReactNode,
} from 'react';

/**
 * A form tells the dialog or the page around it that it has unsaved changes.
 * The dialog then asks before it closes.
 */
interface UnsavedRegistry {
  set(id: string, dirty: boolean): void;
}

const UnsavedContext = createContext<UnsavedRegistry | null>(null);

export function useUnsavedRegistry(): { registry: UnsavedRegistry; hasUnsaved: () => boolean } {
  const dirty = useRef(new Set<string>());
  const registry = useMemo<UnsavedRegistry>(
    () => ({
      set(id, isDirty) {
        if (isDirty) dirty.current.add(id);
        else dirty.current.delete(id);
      },
    }),
    [],
  );
  const hasUnsaved = useCallback(() => dirty.current.size > 0, []);
  return { registry, hasUnsaved };
}

export function UnsavedProvider(props: { registry: UnsavedRegistry; children: ReactNode }) {
  return <UnsavedContext value={props.registry}>{props.children}</UnsavedContext>;
}

/** Call this in a form that you build without `useForm`. */
export function useUnsavedChanges(isDirty: boolean): void {
  const registry = useContext(UnsavedContext);
  const id = useId();
  useEffect(() => {
    registry?.set(id, isDirty);
    return () => registry?.set(id, false);
  }, [registry, id, isDirty]);
}
