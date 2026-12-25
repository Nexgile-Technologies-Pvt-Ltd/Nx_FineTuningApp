import { cleanup } from '@testing-library/react';
import { afterEach } from 'vitest';

// Vitest runs without global functions here, so the library cannot do this itself.
afterEach(cleanup);
