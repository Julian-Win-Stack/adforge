// The mail domains most people type, which a mistyped one is measured against.
const COMMON = [
  "gmail.com",
  "yahoo.com",
  "hotmail.com",
  "outlook.com",
  "icloud.com",
  "comcast.net",
  "protonmail.com",
];
// Real domains one letter away from a common one: never a typo.
const REAL = new Set([...COMMON, "ymail.com", "mail.com", "email.com"]);

/** Whether `typed` is `right` with one letter missing, added or wrong, or two swapped. */
function oneSlipApart(typed: string, right: string): boolean {
  if (typed === right || Math.abs(typed.length - right.length) > 1) return false;
  let start = 0;
  while (start < typed.length && typed[start] === right[start]) start += 1;
  const a = typed.slice(start);
  const b = right.slice(start);
  if (a.length !== b.length) return a.length > b.length ? a.slice(1) === b : a === b.slice(1);
  const swapped = a[0] === b[1] && a[1] === b[0] && a.slice(2) === b.slice(2);
  return a.slice(1) === b.slice(1) || swapped;
}

/** The email the person probably meant when its domain looks like a mistyped common one
 * ("sara@gmial.com" gives "sara@gmail.com"), else null. */
export function suggestedEmail(email: string): string | null {
  const at = email.lastIndexOf("@");
  if (at < 1) return null;
  const domain = email.slice(at + 1).toLowerCase();
  if (REAL.has(domain)) return null;
  const meant = COMMON.find((one) => oneSlipApart(domain, one));
  return meant === undefined ? null : `${email.slice(0, at)}@${meant}`;
}
