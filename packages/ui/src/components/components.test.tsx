import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';

import { UnsavedProvider, useUnsavedRegistry } from '../lib/unsaved';
import { Button } from './Button';
import { TextField } from './fields';
import { Form, useForm } from './Form';

afterEach(cleanup);

describe('Button', () => {
  it('keeps the focus when the reason that blocked it goes away', () => {
    const { rerender } = render(<Button blockedReason="Type the name first.">Delete</Button>);
    screen.getByRole('button').focus();
    rerender(<Button blockedReason={null}>Delete</Button>);
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Delete' }));
    expect(screen.queryByText('Type the name first.')).toBeNull();
  });
});

/** A form in a page. `page.hasUnsaved` is what the app asks before it leaves the page. */
function Page(props: { page: { hasUnsaved?: () => boolean }; save: () => Promise<void> }) {
  const { registry, hasUnsaved } = useUnsavedRegistry();
  props.page.hasUnsaved = hasUnsaved;
  const form = useForm({ initial: { name: '' }, onSubmit: props.save });
  return (
    <UnsavedProvider registry={registry}>
      <Form form={form} submitLabel="Save">
        <TextField label="Name" {...form.field('name')} />
      </Form>
    </UnsavedProvider>
  );
}

describe('Form', () => {
  it('may lead to the next screen while it saves, but not when saving failed', async () => {
    let refuse!: (error: Error) => void;
    const page: { hasUnsaved?: () => boolean } = {};
    const save = () => new Promise<void>((_, reject) => (refuse = reject));
    render(<Page page={page} save={save} />);
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Claims' } });
    expect(page.hasUnsaved?.()).toBe(true);
    await act(async () => void fireEvent.click(screen.getByRole('button', { name: 'Save' })));
    expect(page.hasUnsaved?.()).toBe(false);
    await act(async () => refuse(new Error('No space left.')));
    expect(page.hasUnsaved?.()).toBe(true);
    expect(screen.getByText('No space left.')).toBeTruthy();
  });
});
