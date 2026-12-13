/** 208. kör (a53cc3dd): gyakori domain-elgépelések (hmail.com → gmail.com) —
 * a visszautasított ajánlat-e-mail oka egy ilyen volt. Csak javaslat, az
 * űrlap nem írja át magától. */
const FIXES: Record<string, string> = {
  "hmail.com": "gmail.com", "gmial.com": "gmail.com", "gamil.com": "gmail.com", "gmali.com": "gmail.com",
  "gnail.com": "gmail.com", "gmai.com": "gmail.com", "gmail.co": "gmail.com", "gmail.cm": "gmail.com",
  "gmail.hu": "gmail.com", "gmail.con": "gmail.com", "freemail.com": "freemail.hu", "citromail.com": "citromail.hu",
  "hotmail.hu": "hotmail.com", "hotmal.com": "hotmail.com", "outlook.hu": "outlook.com", "yahoo.co": "yahoo.com",
  "yaho.com": "yahoo.com", "icloud.hu": "icloud.com", "t-online.com": "t-online.hu", "upcmail.com": "upcmail.hu",
};

export function emailTypoSuggestion(value: string | null | undefined): string | null {
  const v = (value ?? "").trim().toLowerCase();
  const at = v.lastIndexOf("@");
  if (at < 1) return null;
  const fix = FIXES[v.slice(at + 1)];
  return fix ? v.slice(0, at + 1) + fix : null;
}
