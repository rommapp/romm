// FastAPI puts the useful text in `response.data.detail`; axios' own
// `message` is a generic "Request failed with status code N".
import axios from "axios";

/** One refused value of a 422, by FastAPI's name for each part. */
interface RefusedValue {
  loc?: (string | number)[];
  msg?: string;
}

function detailText(detail: unknown): string {
  if (typeof detail === "string") return detail;
  if (!Array.isArray(detail)) return "";
  return detail
    .filter((refused: RefusedValue | null) => refused?.msg)
    .map(({ loc, msg }: RefusedValue) => {
      const field = loc?.at(-1);
      return typeof field === "string" ? `${field}: ${msg}` : msg;
    })
    .join("; ");
}

/** `fallback`, when given, stands in for anything but the server's own detail. */
export function errorMessage(err: unknown, fallback?: string): string {
  if (axios.isAxiosError(err)) {
    return detailText(err.response?.data?.detail) || (fallback ?? err.message);
  }
  return fallback ?? (err instanceof Error ? err.message : String(err));
}
