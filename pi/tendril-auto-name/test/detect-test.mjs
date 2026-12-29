// Behavioural contract for the vendored duplicate-naming-extension
// detector (pi/tendril-auto-name/detect.ts), run under plain node:
//   node pi/tendril-auto-name/test/detect-test.mjs
// The Python installer (bin/tendril_naming.py) implements the same rule
// over the same third-party-naming-packages.json list; tests/test_naming.py
// invokes this file and asserts the parity contract.
import { detectNamingPackageCollisions, normalizePackageEntry } from "../detect.ts";

let failures = 0;
const check = (cond, what) => {
	if (!cond) {
		failures += 1;
		console.log(`FAIL ${what}`);
	}
};
const eq = (got, want, what) => {
	const g = JSON.stringify(got);
	const w = JSON.stringify(want);
	if (g !== w) {
		failures += 1;
		console.log(`FAIL ${what}\n  got  ${g}\n  want ${w}`);
	}
};

// normalization
eq(normalizePackageEntry("npm:pi-auto-session-name"), "pi-auto-session-name", "npm scheme stripped");
eq(normalizePackageEntry("npm:pi-auto-session-name@0.1.1"), "pi-auto-session-name", "version stripped");
eq(normalizePackageEntry("git:github.com/edxeth/pi-auto-session-titles@v1"), "edxeth/pi-auto-session-titles", "git host + version stripped");
eq(normalizePackageEntry("git:github.com/edxeth/pi-auto-session-titles"), "edxeth/pi-auto-session-titles", "git host stripped");
eq(normalizePackageEntry("@pixu1980/pi-sessions"), "@pixu1980/pi-sessions", "scope kept");
eq(normalizePackageEntry("@pixu1980/pi-sessions@2.0.0"), "@pixu1980/pi-sessions", "scoped version stripped");
eq(normalizePackageEntry("pi-sessions-turbo"), "pi-sessions-turbo", "bare passes");

// settings.json packages collisions
eq(
	detectNamingPackageCollisions({
		packages: ["npm:pi-zai-mcp", "npm:pi-auto-session-name", "git:github.com/edxeth/pi-auto-session-titles@v1"],
		extensionEntries: ["tendril-session-title.ts", "herdr-agent-state.ts"],
	}),
	[
		{ kind: "settings-package", entry: "npm:pi-auto-session-name", match: "pi-auto-session-name" },
		{ kind: "settings-package", entry: "git:github.com/edxeth/pi-auto-session-titles@v1", match: "edxeth/pi-auto-session-titles" },
	],
	"two package collisions, no false positives on zai-mcp or the courier",
);

// extension-dir collisions (file or directory names, suffix optional)
eq(
	detectNamingPackageCollisions({
		packages: [],
		extensionEntries: ["pi-sessions", "pi-session-auto-rename.ts", "tendril-auto-name"],
	}),
	[
		{ kind: "extension-dir", entry: "pi-sessions", match: "@pixu1980/pi-sessions" },
		{ kind: "extension-dir", entry: "pi-session-auto-rename.ts", match: "pi-session-auto-rename" },
	],
	"extension-dir collisions",
);

// clean installs produce nothing
eq(
	detectNamingPackageCollisions({
		packages: ["npm:pi-subagents", "npm:@tintinweb/pi-subagents", "npm:context-mode"],
		extensionEntries: ["tendril-session-title.ts", "herdr-agent-state.ts"],
	}),
	[],
	"no collisions on a clean host",
);

// garbage input tolerated
eq(detectNamingPackageCollisions({ packages: null, extensionEntries: undefined }), [], "non-array inputs tolerated");
eq(detectNamingPackageCollisions({ packages: [42, "", "npm:pi-sessions-turbo"], extensionEntries: [null] }), [{ kind: "settings-package", entry: "npm:pi-sessions-turbo", match: "pi-sessions-turbo" }], "non-string entries skipped");

if (failures > 0) {
	console.log(`${failures} failure(s)`);
	process.exit(1);
}
console.log("ok: naming-package collision detector parity holds");
process.exit(0);
