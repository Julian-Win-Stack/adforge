/** Sends the browser to another site's page, such as Stripe's card page. Its own module so
 * page tests can stand in for leaving the page. */
export function goTo(url: string): void {
  window.location.assign(url);
}
