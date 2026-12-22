import type { OverlayRuleField } from '../../src/api/overlays'

// A rule field as the backend describes it: what a test does not say is the backend's own default
export const ruleField = (said: Pick<OverlayRuleField, 'key' | 'label' | 'group' | 'kind' | 'ops'> & Partial<OverlayRuleField>): OverlayRuleField => ({
  options: [], help: '', placeholder: '', step: 1, pattern: '', needs: [], suggest: '', multi: false, start: null, region: false, offered: true, ...said,
})
