import { useId, useRef, useState, type DragEvent, type ReactNode } from 'react';

import { cx } from '../lib/cx';
import { announce } from '../lib/announce';
import { formatBytes, plural } from '../lib/format';
import { Button } from './Button';
import { Icon } from './Icon';

export interface RefusedFile {
  name: string;
  reason: string;
}

export interface FileDropProps {
  /** What the files are for: "Documents to add". */
  label: string;
  /** Endings with the dot: [".pdf", ".docx"]. Everything is allowed when left out. */
  accept?: readonly string[];
  maxBytes?: number;
  multiple?: boolean;
  onFiles: (files: File[]) => void;
  /**
   * Opens another chooser, such as the one of the desktop shell, in place of the
   * browser's own. It calls `onFiles` or your own code itself.
   */
  onChoose?: () => void;
  blockedReason?: string | null;
  children?: ReactNode;
}

export function checkFiles(
  files: readonly File[],
  rules: Pick<FileDropProps, 'accept' | 'maxBytes' | 'multiple'>,
): { taken: File[]; refused: RefusedFile[] } {
  const taken: File[] = [];
  const refused: RefusedFile[] = [];
  for (const file of files) {
    const name = file.name.toLowerCase();
    if (rules.accept && !rules.accept.some((ending) => name.endsWith(ending.toLowerCase()))) {
      refused.push({ name: file.name, reason: `Only ${rules.accept.join(', ')} can be added.` });
    } else if (rules.maxBytes !== undefined && file.size > rules.maxBytes) {
      refused.push({
        name: file.name,
        reason: `It has ${formatBytes(file.size)}. The limit is ${formatBytes(rules.maxBytes)}.`,
      });
    } else if (rules.multiple === false && taken.length === 1) {
      refused.push({ name: file.name, reason: 'Only one file can be added here.' });
    } else {
      taken.push(file);
    }
  }
  return { taken, refused };
}

/** Drop files, or press the button. Refused files are listed with the reason. */
export function FileDrop(props: FileDropProps) {
  const { label, accept, maxBytes, multiple = true, onFiles, onChoose, blockedReason } = props;
  const id = useId();
  const input = useRef<HTMLInputElement>(null);
  const [over, setOver] = useState(false);
  const [refused, setRefused] = useState<RefusedFile[]>([]);

  function take(files: readonly File[]) {
    if (blockedReason || files.length === 0) return;
    const result = checkFiles(files, { accept, maxBytes, multiple });
    setRefused(result.refused);
    if (result.taken.length > 0) onFiles(result.taken);
    announce(
      [
        `${plural(result.taken.length, 'file', 'files')} added.`,
        result.refused.length > 0 && `${plural(result.refused.length, 'file', 'files')} refused.`,
      ]
        .filter(Boolean)
        .join(' '),
    );
  }

  function handleDrop(event: DragEvent) {
    event.preventDefault();
    setOver(false);
    take([...event.dataTransfer.files]);
  }

  const limits = [
    accept && accept.join(', '),
    maxBytes !== undefined && `up to ${formatBytes(maxBytes)} each`,
  ]
    .filter(Boolean)
    .join(', ');

  return (
    <div className="nx-field" role="group" aria-labelledby={`${id}-label`}>
      <span className="nx-label" id={`${id}-label`}>
        {label}
      </span>
      <div
        className={cx('nx-drop', over && 'nx-drop-over')}
        onDragOver={(event) => {
          event.preventDefault();
          if (!blockedReason) setOver(true);
        }}
        onDragLeave={() => setOver(false)}
        onDrop={handleDrop}
      >
        <Icon name="upload" />
        <span>{over ? 'Let go to add the files' : 'Drop files here, or'}</span>
        <Button
          blockedReason={blockedReason ?? null}
          aria-describedby={limits ? `${id}-limits` : undefined}
          onClick={() => (onChoose ? onChoose() : input.current?.click())}
        >
          Choose files
        </Button>
        {limits && (
          <span className="nx-hint" id={`${id}-limits`}>
            {limits}
          </span>
        )}
        <input
          ref={input}
          hidden
          type="file"
          data-testid={`file-input-${label}`}
          accept={accept?.join(',')}
          multiple={multiple}
          onChange={(event) => {
            take([...(event.target.files ?? [])]);
            // Choosing the same file again must count as a change.
            event.target.value = '';
          }}
        />
      </div>
      {props.children}
      {refused.length > 0 && (
        <ul className="nx-refused-files" aria-label="Files that were refused">
          {refused.map((file, index) => (
            <li key={`${index}-${file.name}`}>
              <Icon name="stateBad" />
              <span>
                <strong>{file.name}</strong> was not added. {file.reason}
              </span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
