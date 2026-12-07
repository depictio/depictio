/**
 * Contract check for project visibility in three positions.
 *
 * Run:  cd depictio/viewer && pnpm run check:visibility
 *
 * Executes the real helpers in `src/projects/detail/projectVisibility.ts`:
 * which position a stored project reads as, which positions the
 * SegmentedControl offers on each kind of instance, and which moves ask for a
 * confirmation. Mirrors `project_visibility` and `PUT /projects/{id}/visibility`.
 */

import {
  needsAcknowledgement,
  needsConfirmation,
  showInternalReadonlyRow,
  unavailableReason,
  visibilityOf,
} from '../src/projects/detail/projectVisibility.ts';

let failures = 0;
function check(label, actual, expected) {
  const ok = JSON.stringify(actual) === JSON.stringify(expected);
  if (!ok) failures++;
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${label}`);
  if (!ok) console.log(`        got ${JSON.stringify(actual)} want ${JSON.stringify(expected)}`);
}

const sso = { publicMode: false, singleUserMode: false, anonymousPublicEnabled: false };
const ssoOn = { ...sso, anonymousPublicEnabled: true };
const pub = { publicMode: true, singleUserMode: false, anonymousPublicEnabled: false };
const single = { publicMode: false, singleUserMode: true, anonymousPublicEnabled: true };

check('private', visibilityOf({ is_public: false }, sso), 'private');
check('stale flag on a private project', visibilityOf({ is_public: false, anonymous_read: true }, sso), 'private');
check('instance', visibilityOf({ is_public: true }, sso), 'instance');
check('instance (null flag)', visibilityOf({ is_public: true, anonymous_read: null }, sso), 'instance');
check('public', visibilityOf({ is_public: true, anonymous_read: true }, sso), 'public');
check('public mode: is_public is public', visibilityOf({ is_public: true }, pub), 'public');
check('no project', visibilityOf(null, sso), 'private');

check('sso, switch off: public refused', unavailableReason('public', 'instance', sso) !== null, true);
check('sso, switch on: public offered', unavailableReason('public', 'private', ssoOn), null);
check('sso: instance offered', unavailableReason('instance', 'private', sso), null);
check('sso, switch off: a public project may stay', unavailableReason('public', 'public', sso), null);
check('public mode: instance refused', unavailableReason('instance', 'private', pub) !== null, true);
check('public mode: public offered without the switch', unavailableReason('public', 'private', pub), null);
check('single user: public refused', unavailableReason('public', 'private', single) !== null, true);
check('always may go private', unavailableReason('private', 'public', pub), null);

check('up asks', needsConfirmation('private', 'instance'), true);
check('down is immediate', needsConfirmation('public', 'instance'), false);
check('down to private is immediate', needsConfirmation('instance', 'private'), false);
check('public needs the acknowledgement', needsAcknowledgement('private', 'public'), true);
check('instance does not', needsAcknowledgement('private', 'instance'), false);

check('internal row under instance', showInternalReadonlyRow('instance', false), true);
check('internal row under private', showInternalReadonlyRow('private', false), true);
check('internal row hidden under public', showInternalReadonlyRow('public', false), false);
check('internal row kept while on', showInternalReadonlyRow('public', true), true);

if (failures) {
  console.error(`\n${failures} check(s) failed`);
  process.exit(1);
}
console.log('\nall visibility checks passed');
