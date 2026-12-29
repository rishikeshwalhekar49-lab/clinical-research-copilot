/** Call the API. Throws an Error whose message can be shown to the user. */
export async function call(path, body) {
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
  const data = await response.json().catch(() => null);
  if (!response.ok || !data) throw new Error(data?.message ?? "The server didn't answer properly. Try again.");
  return data;
}
