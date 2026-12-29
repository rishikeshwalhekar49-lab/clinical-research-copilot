/** Every Error thrown here has a message that can be shown to the user. */
async function send(path, body) {
  let response;
  try {
    response = await fetch(`/api/${path}`, body && {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  } catch {
    throw new Error("Can't reach the server. Check your connection, then try again.");
  }
  if (response.ok) return response;
  const data = await response.json().catch(() => null);
  throw Object.assign(new Error(data?.message ?? "The server didn't answer properly. Try again."), { status: response.status });
}

export const start = async () => (await send("start")).json();
export const history = async () => (await send("history")).json();

/** Post, call onStep for each step of the trace as it happens, and return the final result. */
export async function run(path, body, onStep) {
  const reader = (await send(path, body)).body.getReader();
  const decoder = new TextDecoder();
  let text = "";
  for (;;) {
    const { done, value } = await reader.read().catch(() => ({ done: true }));
    if (done) throw new Error("The connection was lost before the answer arrived. Try again.");
    text += decoder.decode(value, { stream: true });
    const messages = text.split("\n\n");
    text = messages.pop();      // the last one may still be incomplete
    for (const message of messages) {
      const { event, result, error } = JSON.parse(message.replace(/^data: /, ""));
      if (error) throw new Error(error);
      if (result) return result;
      onStep(event);
    }
  }
}
