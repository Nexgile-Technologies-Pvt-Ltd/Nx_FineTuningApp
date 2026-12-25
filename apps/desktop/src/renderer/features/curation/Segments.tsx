import type { Schemas } from '@nexgile/api-client';

/** Two texts in one: what differs is struck out or underlined, and named above. */
export function Segments(props: {
  segments: readonly Schemas['DuplicateSegment'][];
  /** Whose words are struck out, and whose are underlined. */
  one: string;
  two: string;
}) {
  const { segments, one, two } = props;
  return (
    <>
      {segments.some((row) => row.side !== 'both') && (
        <p className="nx-hint">
          <del>{one}</del> <ins>{two}</ins>
        </p>
      )}
      <p className="cur-text">
        {segments.map((row, place) => {
          const key = `${place}`;
          if (row.side === 'both') return <span key={key}>{row.text}</span>;
          const className = row.matters ? 'cur-matters' : undefined;
          return row.side === 'one' ? (
            <del key={key} className={className}>
              {row.text}
            </del>
          ) : (
            <ins key={key} className={className}>
              {row.text}
            </ins>
          );
        })}
      </p>
    </>
  );
}
