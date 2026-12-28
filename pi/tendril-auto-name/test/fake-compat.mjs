// The fake pi-ai compat boundary. `completeSimple` here NEVER touches a
// network: it consults the responder the harness installed for the
// current step and returns a pi-ai-shaped response object. It honors the
// caller's AbortSignal (an aborted request reports stopReason
// "aborted", like the real boundary does).
//
// The extension reaches this module through the loader hook in
// loader.mjs (specifier "@earendil-works/pi-ai/compat"), so the harness
// and the extension share this exact module instance.

export const state = {
	// one entry per completeSimple invocation
	calls: [],
	responder: null, // "ok:<title>" | "error:<msg>" | "aborted" | fn(opts)
};

export function setResponder(responder) {
	state.responder = responder;
}

export function resetCalls() {
	state.calls = [];
}

function respond(description, opts) {
	if (typeof description === "function") return description(opts);
	const d = String(description ?? "");
	if (d.startsWith("ok:")) {
		return { stopReason: "stop", content: [{ type: "text", text: d.slice(3) }] };
	}
	if (d.startsWith("error:")) {
		return { stopReason: "error", errorMessage: d.slice(6) || "naming model request failed" };
	}
	if (d === "aborted") return { stopReason: "aborted" };
	throw new Error(`fake-compat: unknown responder ${JSON.stringify(d)}`);
}

const tick = () => new Promise((resolve) => setTimeout(resolve, 0));

export async function completeSimple(model, messages, opts) {
	const promptText = messages?.messages?.[0]?.content?.find((c) => c && c.type === "text")?.text ?? "";
	state.calls.push({
		model: typeof model === "object" && model !== null ? (model.id ?? String(model)) : String(model),
		prompt: promptText,
		maxTokens: opts?.maxTokens,
		reasoning: opts?.reasoning,
	});
	await tick(); // let the harness interleave renames while in flight
	if (opts?.signal?.aborted) return { stopReason: "aborted" };
	return respond(state.responder, opts);
}
