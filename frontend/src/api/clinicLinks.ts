export function clinicLink(value: string | null | undefined): string | undefined {
  if (!value) return undefined;
  try {
    const url = new URL(value);
    if (url.protocol === 'https:' && !url.username && !url.password &&
        !url.hostname.replace(/\.$/, '').endsWith('.invalid')) {
      return url.href;
    }
  } catch {
    return undefined;
  }
}
