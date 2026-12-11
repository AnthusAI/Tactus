/**
 * Sends the per-launch IDE token on every backend request.
 *
 * The token arrives as a "token" query parameter on the launch URL, is kept in
 * session storage for this tab only, and is removed from the visible address.
 * When the page is served by the backend itself an HttpOnly cookie carries it too.
 */
const TOKEN_STORAGE_KEY = 'tactus-ide-launch-token';

function discoverLaunchToken(): string | null {
  const queryParameters = new URLSearchParams(window.location.search);
  const tokenFromAddress = queryParameters.get('token');
  if (tokenFromAddress) {
    sessionStorage.setItem(TOKEN_STORAGE_KEY, tokenFromAddress);
    queryParameters.delete('token');
    const remainingQuery = queryParameters.toString();
    const cleanedAddress =
      window.location.pathname + (remainingQuery ? `?${remainingQuery}` : '') + window.location.hash;
    window.history.replaceState(null, '', cleanedAddress);
    return tokenFromAddress;
  }
  return sessionStorage.getItem(TOKEN_STORAGE_KEY);
}

function isBackendApiAddress(address: string): boolean {
  try {
    return new URL(address, window.location.href).pathname.startsWith('/api/');
  } catch {
    return false;
  }
}

export function installLaunchTokenTransport(): void {
  const launchToken = discoverLaunchToken();
  if (!launchToken) {
    return;
  }

  const originalFetch = window.fetch.bind(window);
  window.fetch = (input: RequestInfo | URL, init?: RequestInit) => {
    const address = input instanceof Request ? input.url : String(input);
    if (!isBackendApiAddress(address)) {
      return originalFetch(input, init);
    }
    const headers = new Headers(init?.headers ?? (input instanceof Request ? input.headers : undefined));
    headers.set('Authorization', `Bearer ${launchToken}`);
    return originalFetch(input, { ...init, headers });
  };

  const OriginalEventSource = window.EventSource;
  class TokenEventSource extends OriginalEventSource {
    constructor(address: string | URL, configuration?: EventSourceInit) {
      let effectiveAddress = String(address);
      if (isBackendApiAddress(effectiveAddress)) {
        const resolved = new URL(effectiveAddress, window.location.href);
        resolved.searchParams.set('token', launchToken as string);
        effectiveAddress = resolved.toString();
      }
      super(effectiveAddress, configuration);
    }
  }
  window.EventSource = TokenEventSource as typeof EventSource;
}
