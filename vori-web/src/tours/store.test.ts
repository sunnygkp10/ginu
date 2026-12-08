import { beforeEach, describe, expect, it, vi } from 'vitest';
import { configureTourIO, currentStep, reportStep, useTour } from './store';

const command = vi.fn();
const report = vi.fn();

const slot = (o: Record<string, unknown> = {}) => ({
  active: true, id: 'first-run', nonce: 'n1', step: 0, seq: 1, ...o,
});

beforeEach(() => {
  command.mockReset();
  report.mockReset();
  configureTourIO({ command, report });
  useTour.setState({ run: null, ended: [], slot: null });
});

describe('a tour starts only when the server says so', () => {
  it('nothing runs with no slot, an inactive slot, or an unknown tour', () => {
    useTour.getState().adopt(undefined, { phone: false });
    useTour.getState().adopt({ active: false }, { phone: false });
    expect(useTour.getState().run).toBeNull();
    useTour.getState().adopt(slot({ id: 'no-such-tour' }), { phone: false });
    expect(useTour.getState().run).toBeNull();
    expect(command).toHaveBeenCalledWith('end');
  });

  it('adopts the first-run tour at the server step', () => {
    useTour.getState().adopt(slot({ step: 2 }), { phone: false });
    const run = useTour.getState().run!;
    expect(run.nonce).toBe('n1');
    expect(currentStep(run)?.id).toBe('tasks');
  });

  it('follows a server-side move (the brain ran tour next), once per seq', () => {
    useTour.getState().adopt(slot(), { phone: false });
    useTour.getState().adopt(slot({ step: 1, seq: 2 }), { phone: false });
    expect(useTour.getState().run!.index).toBe(1);
    // a stale echo with an older seq does not move it back
    useTour.getState().adopt(slot({ step: 0, seq: 1 }), { phone: false });
    expect(useTour.getState().run!.index).toBe(1);
  });

  it('an inactive slot ends the run on screen', () => {
    useTour.getState().adopt(slot(), { phone: false });
    useTour.getState().adopt({ active: false, seq: 3 }, { phone: false });
    expect(useTour.getState().run).toBeNull();
  });
});

describe('the card buttons apply at once, then tell the server', () => {
  beforeEach(() => useTour.getState().adopt(slot(), { phone: false }));

  it('Next and Back move locally and send an absolute goto', () => {
    useTour.getState().next();
    expect(useTour.getState().run!.index).toBe(1);
    expect(command).toHaveBeenLastCalledWith('goto 1');
    useTour.getState().back();
    expect(useTour.getState().run!.index).toBe(0);
    expect(command).toHaveBeenLastCalledWith('goto 0');
  });

  it('Back on the first step does nothing', () => {
    useTour.getState().back();
    expect(command).not.toHaveBeenCalled();
  });

  it('Skip moves one step and says it was a skip (the server cuts the speech)', () => {
    useTour.getState().skip();
    expect(useTour.getState().run!.index).toBe(1);
    expect(command).toHaveBeenLastCalledWith('skip 1');
  });

  it('Finish ends it locally at once and sends end', () => {
    useTour.getState().finish();
    expect(useTour.getState().run).toBeNull();
    expect(command).toHaveBeenLastCalledWith('end');
  });

  it('Next past the last step completes the tour', () => {
    const n = useTour.getState().run!.tour.steps.length;
    for (let i = 0; i < n; i++) useTour.getState().next();
    expect(useTour.getState().run).toBeNull();
    expect(command).toHaveBeenLastCalledWith('end completed');
  });
});

describe('never resumes by itself', () => {
  it('a late slot echo of a finished run does not bring it back', () => {
    useTour.getState().adopt(slot(), { phone: false });
    useTour.getState().finish();
    // the server's last pre-end push arrives after the click
    useTour.getState().adopt(slot({ step: 1, seq: 2 }), { phone: false });
    expect(useTour.getState().run).toBeNull();
  });

  it('a NEW run the user asked for (new nonce) does start', () => {
    useTour.getState().adopt(slot(), { phone: false });
    useTour.getState().finish();
    useTour.getState().adopt(slot({ nonce: 'n2', seq: 5 }), { phone: false });
    expect(useTour.getState().run?.nonce).toBe('n2');
  });
});

describe('phone and missing targets', () => {
  it('a phone tour keeps memory and extensions now that every surface exists there', () => {
    useTour.getState().adopt(slot(), { phone: true });
    const ids = useTour.getState().run!.tour.steps.map((s) => s.id);
    expect(ids).toContain('memory');
    expect(ids).toContain('extensions');
  });

  it('a target that never mounts is passed over, not stalled on', () => {
    useTour.getState().adopt(slot(), { phone: false });
    const before = useTour.getState().run!.tour.steps.length;
    useTour.getState().passMissing();
    const run = useTour.getState().run!;
    expect(run.tour.steps.length).toBe(before - 1);
    expect(currentStep(run)?.id).toBe('agents');
  });
});

describe('the report carries the verbatim lead and the next surface', () => {
  it('reports step, total, lead, and the next title', () => {
    useTour.getState().adopt(slot(), { phone: false });
    const run = useTour.getState().run!;
    reportStep(run);
    const p = report.mock.calls[0][0];
    expect(p.nonce).toBe('n1');
    expect(p.step).toBe(0);
    expect(p.total).toBe(run.tour.steps.length);
    expect(p.lead).toBe(run.tour.steps[0].lead);
    expect(p.next_title).toBe(run.tour.steps[1].title);
    expect(p.ask).toBe('questions');
  });
});
