import { AsyncLocalStorage } from "node:async_hooks";

import { PythonApiError } from "../services/python-response.server";
import { REQUEST_TIMEOUT_MS } from "../services/python-transport.server";

interface RequestReadStore {
  reads: Map<string, Promise<unknown>>;
}

const requestReads = new AsyncLocalStorage<RequestReadStore>();

export function runWithRequestCache<T>(
  request: Request,
  next: () => Promise<T>,
): Promise<T> {
  if (request.method !== "GET" && request.method !== "HEAD") return next();
  return requestReads.run({ reads: new Map() }, next);
}

export function dedupRequestRead<T>(
  key: string,
  load: (timeoutMs?: number) => Promise<T>,
  timeoutMs?: number,
): Promise<T> {
  const store = requestReads.getStore();
  if (store === undefined) return load(timeoutMs);
  let shared = store.reads.get(key) as Promise<T> | undefined;
  if (shared === undefined) {
    shared = load(undefined);
    const pending = shared;
    pending.catch(() => {
      if (store.reads.get(key) === pending) store.reads.delete(key);
    });
    store.reads.set(key, pending);
  }
  if (timeoutMs === undefined || timeoutMs >= REQUEST_TIMEOUT_MS) {
    return shared;
  }
  return withCallerTimeout(shared, timeoutMs);
}

function withCallerTimeout<T>(promise: Promise<T>, timeoutMs: number): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const timer = setTimeout(
      () => reject(new PythonApiError(503, { error: "timeout" })),
      timeoutMs,
    );
    promise.then(
      (value) => {
        clearTimeout(timer);
        resolve(value);
      },
      (cause) => {
        clearTimeout(timer);
        reject(cause);
      },
    );
  });
}
