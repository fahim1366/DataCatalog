import { describe, it, expect } from 'vitest';
import { environment } from './environment';
import { environment as prodEnvironment } from './environment.prod';

describe('Environment Configuration', () => {
  it('should have production=false in development environment', () => {
    expect(environment.production).toBe(false);
  });

  it('should have production=true in production environment', () => {
    expect(prodEnvironment.production).toBe(true);
  });
});
