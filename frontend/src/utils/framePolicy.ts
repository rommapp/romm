// The content policy of a frame a player runs in, which decides what a game can
// load there.

/** A URL as a policy source, without its query. A path may hold characters that
 *  would end the source or the attribute. */
export function policySource(url: string): string {
  const { origin, pathname } = new URL(url, document.baseURI);
  return (
    origin +
    pathname.replace(
      /[;,&'"<>]/g,
      (char) => `%${char.charCodeAt(0).toString(16).toUpperCase()}`,
    )
  );
}

/** A nonce for the inline scripts a frame's document starts with. */
export function policyNonce(): string {
  return crypto.getRandomValues(new Uint32Array(4)).join("");
}

/** The meta tag of a policy that denies everything `sources` does not list. */
export function framePolicy(sources: Record<string, string>): string {
  const policy = Object.entries({
    "default-src": "'none'",
    ...sources,
    "form-action": "'none'",
    "base-uri": "'none'",
  })
    .map(([directive, allowed]) => `${directive} ${allowed}`)
    .join("; ");
  return `<meta http-equiv="Content-Security-Policy" content="${policy}">`;
}
