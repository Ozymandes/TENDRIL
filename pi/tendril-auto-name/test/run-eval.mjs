// Hermetic scenario driver for the vendored tendril-auto-name extension.
//
//   node --import ./test/hooks.mjs test/run-eval.mjs <scenarios.json>
//
// Prints one JSON result object per line to stdout (last line:
// {"summary": ...}), exits 0 when every scenario ran (scenario-level
// EXPECTATIONS are asserted by the Python suite — this driver only
// reports what the extension did). No network: the pi-ai compat boundary
// is the local fake (loader.mjs → fake-compat.mjs), the config dir and
// "project" are fresh temp dirs, and the clock is faked so cooldown
// windows are deterministic.
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

const scenariosPath = process.argv[2];
if (!scenariosPath) {
	console.error("usage: run-eval.mjs <scenarios.json>");
	process.exit(2);
}
const scenarios = JSON.parse(fs.readFileSync(scenariosPath, "utf8"));
if (!Array.isArray(scenarios)) {
	console.error("scenarios file must be a JSON array");
	process.exit(2);
}

const { default: install } = await import("../index.ts");
const { state, setResponder, resetCalls } = await import("./fake-compat.mjs");

// ---- faked clock (the RequestGate cooldown reads Date.now()) ----
let nowMs = 1_700_000_000_000;
const realDateNow = Date.now;
Date.now = () => nowMs;

// ---- faked long timers: a retry in two hours is a step, not a wait ----
let timers = [];
const realSetTimeout = globalThis.setTimeout;
const realClearTimeout = globalThis.clearTimeout;
globalThis.setTimeout = (fn, ms, ...rest) => {
	if (!(ms >= 1000)) return realSetTimeout(fn, ms, ...rest);
	const t = { at: nowMs + ms, fn, unref() {} };
	timers.push(t);
	return t;
};
globalThis.clearTimeout = (t) => {
	if (timers.includes(t)) timers = timers.filter((x) => x !== t);
	else realClearTimeout(t);
};
const idle = async () => { for (let i = 0; i < 8; i += 1) await new Promise((r) => realSetTimeout(r, 0)); };
let stateDir = null;

function buildSessionManager(entrySpecs) {
	const entries = [];
	let prev = null;
	let i = 0;
	for (const spec of entrySpecs) {
		i += 1;
		const id = `e${i}`;
		if (spec.compaction !== undefined) {
			entries.push({ type: "compaction", id, parentId: prev, summary: spec.compaction });
		} else {
			entries.push({
				type: "message", id, parentId: prev,
				message: { role: spec.role, content: [{ type: "text", text: spec.text }] },
			});
		}
		prev = id;
	}
	const byId = new Map(entries.map((e) => [e.id, e]));
	return {
		getLeafEntry: () => (entries.length ? entries.at(-1) : undefined),
		getEntry: (id) => byId.get(id),
	};
}

async function runScenario(sc) {
	resetCalls();
	setResponder(null);
	nowMs = 1_700_000_000_000;
	const home = fs.mkdtempSync(path.join(os.tmpdir(), "tendril-auto-name-eval-"));
	const agentDir = path.join(home, "agent");
	const extDir = path.join(agentDir, "extensions");
	fs.mkdirSync(extDir, { recursive: true });
	if (sc.config !== null && sc.config !== undefined) {
		fs.writeFileSync(path.join(extDir, "auto-session-name.json"), JSON.stringify(sc.config));
	}
	process.env.PI_CODING_AGENT_DIR = agentDir;
	timers = [];
	// scenarios of one host share its state when they say so
	if (!sc.sameHost || !stateDir) stateDir = fs.mkdtempSync(path.join(os.tmpdir(), "tendril-auto-name-state-"));
	process.env.TENDRIL_STATE_DIR = stateDir;

	const projectDir = path.join(home, "project");
	fs.mkdirSync(projectDir, { recursive: true });

	const handlers = {};
	const commands = {};
	const pi = {
		name: null, names: [], entries: [], notifications: [],
		on: (ev, fn) => { handlers[ev] = fn; },
		getSessionName: () => pi.name,
		setSessionName: (n) => { pi.name = n; pi.names.push(n); },
		appendEntry: (type, data) => { pi.entries.push({ type, data }); },
		registerCommand: (name, cmd) => { commands[name] = cmd; },
	};
	if (sc.presetName) pi.name = sc.presetName;

	const ctx = {
		cwd: projectDir,
		isProjectTrusted: () => false,
		hasUI: true,
		ui: {
			notify: (message, kind) => pi.notifications.push({ message, kind }),
			confirm: async () => true,
		},
		sessionManager: buildSessionManager(sc.resumed ? sc.entries ?? [] : []),
		modelRegistry: {
			find: (provider, model) => ({ id: model, provider, api: "openai-completions" }),
			getApiKeyAndHeaders: async () => ({ ok: true, apiKey: "test-key", headers: {}, env: {} }),
		},
	};

	install(pi);
	if (sc.resumed) setResponder(sc.resumed);
	await handlers.session_start({ reason: "startup" }, ctx);
	await idle();
	ctx.sessionManager = buildSessionManager(sc.entries ?? []);
	if (sc.child) ctx.sessionManager.getHeader = () => ({ parentSession: "/parent.jsonl" });
	let pending = null;
	for (const step of sc.steps ?? []) {
		if (step.type === "settle") {
			setResponder(step.respond);
			await handlers.agent_settled({}, ctx);
		} else if (step.type === "settleAsync") {
			setResponder(step.respond);
			pending = handlers.agent_settled({}, ctx);
		} else if (step.type === "awaitSettle") {
			await pending;
			pending = null;
		} else if (step.type === "rename") {
			await handlers.session_info_changed({ name: step.name }, ctx);
		} else if (step.type === "shutdown") {
			handlers.session_shutdown();
		} else if (step.type === "prompt") {
			setResponder(step.respond);
			const returned = handlers.before_agent_start({ prompt: step.text }, ctx);
			if (returned !== undefined) throw new Error("the turn was held up");
			await idle();
		} else if (step.type === "timer") {
			// the next retry comes due
			setResponder(step.respond);
			timers.sort((a, b) => a.at - b.at);
			const t = timers.shift();
			if (t) { nowMs = Math.max(nowMs, t.at); t.fn(); await idle(); }
		} else if (step.type === "advance") {
			nowMs += step.ms;
		} else if (step.type === "autoName") {
			const cmd = commands["auto-name"];
			if (!cmd) throw new Error("auto-name command not registered");
			setResponder(step.respond);
			await cmd.handler([], ctx);
		} else {
			throw new Error(`unknown step ${JSON.stringify(step)}`);
		}
	}

	const result = {
		scenario: sc.name,
		name: pi.name,
		names: pi.names,
		marker: pi.entries.length ? pi.entries[0] : null,
		llmCalls: state.calls.length,
		waits: timers.map((t) => t.at - 1_700_000_000_000),
		clock: nowMs - 1_700_000_000_000,
		warnings: pi.notifications.filter((n) => n.kind === "warning").length,
		notifications: pi.notifications.map((n) => ({ kind: n.kind, message: n.message })),
		promptHasSummary: state.calls.some((c) => c.prompt.includes("Earlier session summary")),
		promptChars: state.calls.reduce((m, c) => Math.max(m, c.prompt.length), 0),
	};
	fs.rmSync(home, { recursive: true, force: true });
	return result;
}

try {
	for (const sc of scenarios) {
		let out;
		try {
			out = await runScenario(sc);
		} catch (error) {
			out = { scenario: sc.name, error: error instanceof Error ? error.message : String(error) };
		}
		console.log(JSON.stringify(out));
	}
	console.log(JSON.stringify({ summary: `${scenarios.length} scenarios` }));
	Date.now = realDateNow;
	process.exit(0);
} catch (error) {
	console.error(error?.stack ?? String(error));
	Date.now = realDateNow;
	process.exit(1);
}
