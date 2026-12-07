/**
 * Per-tab conversation navigation: the open conversation is part of this tab's URL,
 * e.g. index.html#conversation=<uuid>.
 *
 * Why the URL and not localStorage: localStorage is shared by every tab of the origin, so the
 * last tab to write would win on reload. The URL fragment is per tab, survives reload, supports
 * back/forward and is never sent to the server. Only the id is stored — never message content.
 */

export const CONVERSATION_PARAM = "conversation";
const CONVERSATION_ID_REGEX = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** Extract a well-formed conversation id from a URL fragment, else null. */
export function conversationIdFromHash(hash) {
  const value = new URLSearchParams(String(hash || "").replace(/^#/, "")).get(CONVERSATION_PARAM);
  return value && CONVERSATION_ID_REGEX.test(value) ? value : null;
}

/**
 * @param {{ location: { href: string, hash: string }, history: {
 *   pushState: (data: unknown, unused: string, url: string) => void,
 *   replaceState: (data: unknown, unused: string, url: string) => void } }} win
 */
export function createUrlNavigation(win) {
  const navigation = {
    read: () => conversationIdFromHash(win.location.hash),

    /** mode "push" adds a history entry (user navigation), "replace" corrects the current one. */
    write(conversationId, mode) {
      const url = new URL(win.location.href);
      url.hash = conversationId ? `${CONVERSATION_PARAM}=${conversationId}` : "";
      const next = url.href.replace(/#$/, "");
      if (next === win.location.href) return; // no duplicate history entries
      if (mode === "push") {
        win.history.pushState(null, "", next);
      } else {
        win.history.replaceState(null, "", next);
      }
    },

    /** Drop a malformed id (typo, old link) instead of sending it to the API. */
    cleanInvalid() {
      if (win.location.hash && navigation.read() === null) {
        navigation.write(null, "replace");
      }
    },
  };
  return navigation;
}
