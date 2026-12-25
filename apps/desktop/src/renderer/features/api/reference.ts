/** Reads the OpenAPI description of the routes, and puts it into words. */

export interface Schema {
  $ref?: string;
  type?: string;
  format?: string;
  title?: string;
  description?: string;
  anyOf?: Schema[];
  oneOf?: Schema[];
  enum?: (string | number)[];
  const?: string | number | boolean;
  default?: unknown;
  items?: Schema;
  properties?: Record<string, Schema>;
  required?: string[];
  additionalProperties?: Schema | boolean;
  minimum?: number;
  maximum?: number;
  minLength?: number;
  maxLength?: number;
}

interface Content {
  content?: Record<string, { schema?: Schema }>;
}

interface Operation {
  operationId: string;
  summary: string;
  description?: string;
  tags?: string[];
  parameters?: {
    name: string;
    in: string;
    required?: boolean;
    description?: string;
    schema?: Schema;
  }[];
  requestBody?: Content;
  responses?: Record<string, Content>;
  'x-audit'?: string[];
}

export interface Description {
  tags?: { name: string; description?: string }[];
  paths: Record<string, Record<string, Operation>>;
  components?: { schemas?: Record<string, Schema> };
}

export interface Route {
  id: string;
  method: string;
  path: string;
  /** The first sentence of the description. */
  does: string;
  rest: string;
  part: string;
  about: Operation;
}

export interface Field {
  name: string;
  type: string;
  required: boolean;
  about: string;
}

/** A kind of data that the fields of a route name. */
export interface Shape {
  name: string;
  about: string;
  fields: Field[];
}

export function routesOf(description: Description): Route[] {
  const titles = new Map(description.tags?.map((tag) => [tag.name, tag.description ?? tag.name]));
  return Object.entries(description.paths).flatMap(([path, methods]) =>
    Object.entries(methods).map(([method, about]) => {
      const tag = about.tags?.[0] ?? '';
      const words = about.description?.trim() || `${about.summary}.`;
      const end = /[.:](\s|$)/.exec(words);
      const cut = end ? end.index + 1 : words.length;
      return {
        id: about.operationId,
        method: method.toUpperCase(),
        path,
        does: words.slice(0, cut).replace(/\s+/g, ' '),
        rest: words.slice(cut).trim(),
        part: titles.get(tag) ?? tag,
        about,
      };
    }),
  );
}

const nameIn = (schema: Schema) => schema.$ref?.split('/').at(-1);

/** The type of a value, in words. */
export function typeWords(schema: Schema | undefined, known: Record<string, Schema> = {}): string {
  if (!schema) return 'anything';
  const name = nameIn(schema);
  if (name) {
    const meant = known[name];
    return meant?.enum || meant?.const !== undefined ? typeWords(meant, known) : name;
  }
  const choices = schema.anyOf ?? schema.oneOf;
  if (choices) {
    const words = choices.filter((it) => it.type !== 'null').map((it) => typeWords(it, known));
    const all = [...new Set(words)].join(' or ');
    return choices.some((it) => it.type === 'null') ? `${all}, or null` : all;
  }
  if (schema.enum) return schema.enum.map((value) => JSON.stringify(value)).join(', ');
  if (schema.const !== undefined) return JSON.stringify(schema.const);
  switch (schema.type) {
    case 'array':
      return `list of ${typeWords(schema.items, known)}`;
    case 'object':
      return typeof schema.additionalProperties === 'object'
        ? `names, each with ${typeWords(schema.additionalProperties, known)}`
        : 'object';
    case 'string':
      return schema.format === 'date-time' ? 'time' : schema.format === 'date' ? 'day' : 'text';
    case 'integer':
      return 'whole number';
    case 'number':
      return 'number';
    case 'boolean':
      return 'true or false';
    default:
      return 'anything';
  }
}

function limitWords(schema: Schema): string[] {
  const inside = [schema, ...(schema.anyOf ?? [])];
  const find = (key: 'minimum' | 'maximum' | 'maxLength') =>
    inside.map((it) => it[key]).find((value) => value !== undefined);
  const [least, most, longest] = [find('minimum'), find('maximum'), find('maxLength')];
  return [
    ...(least !== undefined ? [`At least ${least}.`] : []),
    ...(most !== undefined ? [`At most ${most}.`] : []),
    ...(longest !== undefined ? [`At most ${longest} characters.`] : []),
  ];
}

function fieldOf(name: string, schema: Schema, required: boolean, known: Record<string, Schema>) {
  const start = schema.default;
  const about = [
    schema.description?.replace(/\s+/g, ' ').trim(),
    ...limitWords(schema),
    ...(!required && start !== undefined && start !== null
      ? [`Without it: ${JSON.stringify(start)}.`]
      : []),
  ];
  return {
    name,
    type: typeWords(schema, known),
    required,
    about: about.filter(Boolean).join(' '),
  };
}

export function parametersOf(route: Route, description: Description): Field[] {
  const known = description.components?.schemas ?? {};
  return (route.about.parameters ?? [])
    .filter((it) => it.in !== 'header')
    .map((it) => {
      const schema = { ...it.schema, ...(it.description ? { description: it.description } : {}) };
      return fieldOf(it.name, schema, it.required ?? false, known);
    });
}

/** What a body holds: its type in words, and the fields of every kind of data in it. */
export function contentOf(
  content: Content | undefined,
  description: Description,
): { type: string; format: string; shapes: Shape[] } | null {
  const first = Object.entries(content?.content ?? {})[0];
  if (!first) return null;
  const known = description.components?.schemas ?? {};
  const [format, { schema }] = first;
  const shapes: Shape[] = [];
  const seen = new Set<string>();
  const visit = (it: Schema | undefined, name?: string) => {
    if (!it) return;
    const next = nameIn(it);
    if (next) {
      if (!seen.has(next)) {
        seen.add(next);
        visit(known[next], next);
      }
      return;
    }
    if (it.properties) {
      const fields = Object.entries(it.properties).map(([field, inside]) =>
        fieldOf(field, inside, it.required?.includes(field) ?? false, known),
      );
      shapes.push({
        name: name ?? it.title ?? 'Body',
        about: it.description?.replace(/\s+/g, ' ') ?? '',
        fields,
      });
    }
    for (const inside of [
      ...Object.values(it.properties ?? {}),
      ...(it.anyOf ?? []),
      ...(it.oneOf ?? []),
      it.items,
      typeof it.additionalProperties === 'object' ? it.additionalProperties : undefined,
    ]) {
      visit(inside);
    }
  };
  visit(schema);
  return { type: typeWords(schema, known), format, shapes };
}

/** The answer when all goes well. */
export function answerOf(route: Route): { status: string; content: Content } | null {
  const found = Object.entries(route.about.responses ?? {}).find(([status]) =>
    /^[23]/.test(status),
  );
  return found ? { status: found[0], content: found[1] } : null;
}
