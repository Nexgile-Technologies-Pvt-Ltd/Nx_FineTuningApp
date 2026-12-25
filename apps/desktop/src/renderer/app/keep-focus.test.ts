import { afterEach, beforeEach, expect, it } from 'vitest';
import { keepFocus } from './keep-focus';

let main: HTMLElement;
let stop: () => void;

beforeEach(() => {
  document.body.innerHTML = `
    <button id="outside">Outside</button>
    <main tabindex="-1">
      <h1 tabindex="-1">Import</h1>
      <section aria-label="A file"><div><button id="choose">Choose a file</button></div></section>
      <button id="alone">Alone</button>
    </main>`;
  main = document.querySelector('main') as HTMLElement;
  stop = keepFocus(main);
});
afterEach(() => stop());

const get = (selector: string) => document.querySelector(selector) as HTMLElement;
const wait = () => new Promise((resolve) => setTimeout(resolve, 150));

it('goes to the part around a button that is gone', async () => {
  get('#choose').focus();
  get('section > div').innerHTML = '<label>Name <input></label>';
  await wait();
  expect(document.activeElement).toBe(get('section'));
});

it('goes to the heading when there is no such part', async () => {
  get('#alone').focus();
  get('#alone').remove();
  await wait();
  expect(document.activeElement).toBe(get('h1'));
});

it('does nothing when the screen moves the focus itself', async () => {
  get('#choose').focus();
  get('section > div').innerHTML = '<input id="name">';
  setTimeout(() => get('#name').focus(), 20);
  await wait();
  expect(document.activeElement).toBe(get('#name'));
});

it('does not bring back a focus that someone has given up', async () => {
  get('#choose').focus();
  get('#choose').blur();
  await wait();
  get('#choose').remove();
  await wait();
  expect(document.activeElement).toBe(document.body);
});

it('leaves everything outside of the screen alone', async () => {
  get('#outside').focus();
  get('#choose').remove();
  get('#outside').remove();
  main.append('changed');
  await wait();
  expect(document.activeElement).toBe(document.body);
});
