/** The parts that the form of a source on another computer is made of. */
export type Values = Readonly<Record<string, string>>;

export interface RemoteField {
  name: string;
  label: string;
  hint: string;
  type?: 'text' | 'secret' | 'choice';
  options?: ReadonlyArray<{ value: string; label: string; hint: string }>;
  optional?: boolean;
  /** Without this, the field is always there. */
  when?: (values: Values) => boolean;
  wrong?: (value: string) => string | null;
}

export interface RemoteKind {
  kind: string;
  /** After “In”, in the list of places where documents can be. */
  label: string;
  /** Whose account a person signs in with, when the kind has `sign_in`: `user`. */
  account?: 'Microsoft' | 'Google';
  /** It says who may see each document, so nobody has to enter it. */
  tellsAccess?: true;
  intro: string;
  fields: readonly RemoteField[];
  /** The computers that the app has to reach, as far as the form can know them. The engine opens
   * only these, and the next screen asks for others, such as the sign-in of an AWS profile. */
  addresses: (values: Values) => string[];
}

/** Rules for `when`: this field has one of these values. */
export const is =
  (name: string, ...wanted: string[]) =>
  (values: Values) =>
    wanted.includes(values[name] ?? '');
export const both =
  (...rules: Array<(values: Values) => boolean>) =>
  (values: Values) =>
    rules.every((rule) => rule(values));

/** `https://store.example:9000`, without a path. `null` when it is something else. */
export function onlyComputer(text: string): URL | null {
  if (!/^https?:\/\//i.test(text) || !URL.canParse(text)) return null;
  const url = new URL(text);
  const more = url.username || url.password || url.search || url.hash;
  return more || url.pathname !== '/' ? null : url;
}

/** A field that another kind has too. */
export function field(kind: RemoteKind, name: string): RemoteField {
  const found = kind.fields.find((known) => known.name === name);
  if (!found) throw new Error(`${kind.kind} has no field ${name}`);
  return found;
}
