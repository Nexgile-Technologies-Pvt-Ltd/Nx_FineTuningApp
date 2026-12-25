import { configure } from '@testing-library/react';

// `nx check` runs everything at the same time, and then a screen can need longer than the usual second.
configure({ asyncUtilTimeout: 4000 });
