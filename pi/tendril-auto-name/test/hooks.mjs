// Registers the import-mapping hook that pins the pi-ai compat boundary
// (the ONLY network boundary this extension uses) to the local fake.
// Invoked as:  node --import <this-file> test/run-eval.mjs ...
import { registerHooks } from "node:module";

const FAKE_URL = new URL("./fake-compat.mjs", import.meta.url).href;

registerHooks({
	resolve(specifier, context, nextResolve) {
		if (specifier.startsWith("@earendil-works/pi-ai")) {
			return { url: FAKE_URL, shortCircuit: true };
		}
		return nextResolve(specifier, context);
	},
});
