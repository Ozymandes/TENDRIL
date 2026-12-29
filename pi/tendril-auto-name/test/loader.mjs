// Resolve/load hooks: every "@earendil-works/pi-ai*" specifier — the
// extension's single outward boundary, imported dynamically inside
// generateTitle — is redirected to the hermetic fake. Everything else
// resolves normally. No network is possible: the fake never opens a
// socket.
const FAKE_URL = new URL("./fake-compat.mjs", import.meta.url).href;

export async function resolve(specifier, context, nextResolve) {
  if (specifier.startsWith("@earendil-works/pi-ai")) {
    return { url: FAKE_URL, shortCircuit: true };
  }
  return nextResolve(specifier, context);
}
