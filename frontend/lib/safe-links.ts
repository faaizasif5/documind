/** The URL if it is an absolute http(s) link, else null. Answers may contain hostile text. */
export function webUrl(href: string | undefined): URL | null {
  if (!href) {
    return null;
  }
  try {
    const url = new URL(href);
    return url.protocol === "http:" || url.protocol === "https:" ? url : null;
  } catch {
    return null;
  }
}
