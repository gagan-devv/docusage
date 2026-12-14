import { vi, type MockInstance } from "vitest";

export type HttpMethod =
  | "GET"
  | "POST"
  | "PUT"
  | "PATCH"
  | "DELETE"
  | "HEAD"
  | "OPTIONS";

export type SupportedStatusCode =
  | 200
  | 201
  | 204
  | 401
  | 403
  | 404
  | 409
  | 422
  | 500
  | 503;

export type RouteMatcher = string | RegExp;

/**
 * Normalized view of an intercepted `fetch` request for assertions and dynamic handlers.
 */
export interface CapturedRequest {
  method: HttpMethod;
  url: string;
  pathname: string;
  searchParams: URLSearchParams;
  headers: Headers;
  rawBody: BodyInit | null;
  json: <T = unknown>() => T;
  formData: () => FormData;
  text: () => string;
}

/**
 * Declarative response specification returned by a fake route.
 */
export interface FakeResponseInit {
  status?: SupportedStatusCode;
  headers?: HeadersInit;
  json?: unknown;
  blob?: Blob;
  pdf?: BlobPart | Blob;
  text?: string;
}

export type FakeResponseSpec = FakeResponseInit | Response;

export type FakeRouteHandler =
  | FakeResponseSpec
  | ((req: CapturedRequest) => FakeResponseSpec | Promise<FakeResponseSpec>);

export interface RouteOptions {
  once?: boolean;
}

interface RegisteredRoute {
  method: HttpMethod;
  matcher: RouteMatcher;
  handler: FakeRouteHandler;
  once: boolean;
}

function normalizeMethod(method?: string): HttpMethod {
  return (method ?? "GET").toUpperCase() as HttpMethod;
}

function extractRawUrl(input: RequestInfo | URL): string {
  if (typeof input === "string") {
    return input;
  }
  if (input instanceof URL) {
    return input.toString();
  }
  return input.url;
}

function extractHeaders(input: RequestInfo | URL, init?: RequestInit): Headers {
  if (init?.headers) {
    return new Headers(init.headers);
  }
  if (typeof Request !== "undefined" && input instanceof Request) {
    return new Headers(input.headers);
  }
  return new Headers();
}

function buildCapturedRequest(
  input: RequestInfo | URL,
  init?: RequestInit,
): CapturedRequest {
  const rawUrl = extractRawUrl(input);
  const parsedUrl = new URL(rawUrl, "http://localhost");
  const method = normalizeMethod(
    init?.method ??
      (typeof Request !== "undefined" && input instanceof Request
        ? input.method
        : undefined),
  );
  const headers = extractHeaders(input, init);
  const rawBody = init?.body ?? null;

  return {
    method,
    url: rawUrl,
    pathname: parsedUrl.pathname,
    searchParams: parsedUrl.searchParams,
    headers,
    rawBody,
    json<T = unknown>(): T {
      if (rawBody === null || rawBody === undefined) {
        throw new Error(
          `[FakeHttpRouter] Cannot parse JSON: ${method} ${rawUrl} has no body.`,
        );
      }
      if (typeof rawBody !== "string") {
        throw new Error(
          `[FakeHttpRouter] Cannot parse JSON: ${method} ${rawUrl} body is not a JSON string.`,
        );
      }
      return JSON.parse(rawBody) as T;
    },
    formData(): FormData {
      if (!(rawBody instanceof FormData)) {
        throw new Error(
          `[FakeHttpRouter] Cannot read FormData: ${method} ${rawUrl} body is not FormData.`,
        );
      }
      return rawBody;
    },
    text(): string {
      if (rawBody === null || rawBody === undefined) {
        return "";
      }
      return typeof rawBody === "string" ? rawBody : String(rawBody);
    },
  };
}

function matchesRoute(
  route: RegisteredRoute,
  req: CapturedRequest,
  fullPath: string,
): boolean {
  if (route.method !== req.method) {
    return false;
  }
  if (typeof route.matcher === "string") {
    if (route.matcher.includes("?")) {
      return fullPath === route.matcher || req.url === route.matcher;
    }
    return req.pathname === route.matcher || req.url === route.matcher;
  }
  if (route.matcher.global || route.matcher.sticky) {
    route.matcher.lastIndex = 0;
  }
  if (route.matcher.test(req.pathname)) {
    return true;
  }
  if (route.matcher.global || route.matcher.sticky) {
    route.matcher.lastIndex = 0;
  }
  return route.matcher.test(fullPath);
}

function buildResponse(spec: FakeResponseSpec): Response {
  if (spec instanceof Response) {
    return spec;
  }

  const status = spec.status ?? 200;
  const headers = new Headers(spec.headers);

  if (status === 204) {
    return new Response(null, { status: 204, headers });
  }

  if (spec.json !== undefined) {
    if (!headers.has("Content-Type")) {
      headers.set("Content-Type", "application/json");
    }
    return new Response(JSON.stringify(spec.json), { status, headers });
  }

  if (spec.pdf !== undefined) {
    const pdfBlob =
      spec.pdf instanceof Blob
        ? spec.pdf
        : new Blob([spec.pdf], { type: "application/pdf" });
    if (!headers.has("Content-Type")) {
      headers.set("Content-Type", "application/pdf");
    }
    return new Response(pdfBlob, { status, headers });
  }

  if (spec.blob !== undefined) {
    if (!headers.has("Content-Type")) {
      headers.set("Content-Type", spec.blob.type || "application/octet-stream");
    }
    return new Response(spec.blob, { status, headers });
  }

  if (spec.text !== undefined) {
    if (!headers.has("Content-Type")) {
      headers.set("Content-Type", "text/plain");
    }
    return new Response(spec.text, { status, headers });
  }

  return new Response(null, { status, headers });
}

/**
 * Deterministic HTTP router over `globalThis.fetch` for offline Vitest tests.
 * Fails loudly when an unmocked route is requested.
 */
export class FakeHttpRouter {
  private routes: RegisteredRoute[] = [];
  private capturedRequests: CapturedRequest[] = [];
  private fetchSpy: MockInstance<typeof globalThis.fetch> | null = null;

  /**
   * Registers a route for an HTTP method and path or regular expression.
   */
  route(
    method: HttpMethod,
    matcher: RouteMatcher,
    handler: FakeRouteHandler,
    options: RouteOptions = {},
  ): this {
    this.routes.push({
      method,
      matcher,
      handler,
      once: options.once ?? false,
    });
    return this;
  }

  get(
    matcher: RouteMatcher,
    handler: FakeRouteHandler,
    options?: RouteOptions,
  ): this {
    return this.route("GET", matcher, handler, options);
  }

  post(
    matcher: RouteMatcher,
    handler: FakeRouteHandler,
    options?: RouteOptions,
  ): this {
    return this.route("POST", matcher, handler, options);
  }

  put(
    matcher: RouteMatcher,
    handler: FakeRouteHandler,
    options?: RouteOptions,
  ): this {
    return this.route("PUT", matcher, handler, options);
  }

  patch(
    matcher: RouteMatcher,
    handler: FakeRouteHandler,
    options?: RouteOptions,
  ): this {
    return this.route("PATCH", matcher, handler, options);
  }

  delete(
    matcher: RouteMatcher,
    handler: FakeRouteHandler,
    options?: RouteOptions,
  ): this {
    return this.route("DELETE", matcher, handler, options);
  }

  /**
   * All intercepted requests in call order.
   */
  get requests(): readonly CapturedRequest[] {
    return this.capturedRequests;
  }

  /**
   * Most recent intercepted request, or `undefined` if none have been made.
   */
  get lastRequest(): CapturedRequest | undefined {
    return this.capturedRequests[this.capturedRequests.length - 1];
  }

  /**
   * Clears recorded request history without removing registered routes.
   */
  clearRequests(): void {
    this.capturedRequests = [];
  }

  /**
   * Installs this router onto `globalThis.fetch` via `vi.spyOn`.
   */
  install(): this {
    if (!this.fetchSpy) {
      this.fetchSpy = vi
        .spyOn(globalThis, "fetch")
        .mockImplementation((input, init) => this.handleFetch(input, init));
    }
    return this;
  }

  /**
   * Restores `globalThis.fetch` to its previous implementation.
   */
  restore(): void {
    if (this.fetchSpy) {
      this.fetchSpy.mockRestore();
      this.fetchSpy = null;
    }
  }

  private async handleFetch(
    input: RequestInfo | URL,
    init?: RequestInit,
  ): Promise<Response> {
    const req = buildCapturedRequest(input, init);
    const fullPath = `${req.pathname}${req.searchParams.toString() ? `?${req.searchParams.toString()}` : ""}`;

    const routeIndex = this.routes.findIndex((route) =>
      matchesRoute(route, req, fullPath),
    );

    if (routeIndex === -1) {
      const registered =
        this.routes.map((r) => `${r.method} ${String(r.matcher)}`).join(", ") ||
        "(none)";
      throw new Error(
        `[FakeHttpRouter] Unmocked fetch request: ${req.method} ${req.url}. Registered routes: ${registered}`,
      );
    }

    this.capturedRequests.push(req);

    const route = this.routes[routeIndex];
    if (route.once) {
      this.routes.splice(routeIndex, 1);
    }

    const spec =
      typeof route.handler === "function"
        ? await route.handler(req)
        : route.handler;

    return buildResponse(spec);
  }
}

/**
 * Creates a `FakeHttpRouter` and immediately installs it on `globalThis.fetch`.
 */
export function installFakeFetch(): FakeHttpRouter {
  return new FakeHttpRouter().install();
}
