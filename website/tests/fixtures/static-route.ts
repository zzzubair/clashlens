import { createElement } from "react";
import { renderToString } from "react-dom/server";
import {
  createStaticRouter,
  StaticRouterProvider,
  type createStaticHandler,
} from "react-router";

type RouteHandler = ReturnType<typeof createStaticHandler>;
type RouteContext = Awaited<ReturnType<RouteHandler["query"]>>;

export function renderRouteMarkup(
  handler: RouteHandler,
  context: RouteContext,
  hydrate = false,
) {
  if (context instanceof Response) throw new Error("unexpected response");
  return renderToString(
    createElement(StaticRouterProvider, {
      router: createStaticRouter(handler.dataRoutes, context),
      context,
      hydrate,
    }),
  );
}

export function renderStaticRoute(handler: RouteHandler, context: RouteContext) {
  return renderRouteMarkup(handler, context).replaceAll("<!-- -->", "");
}

export function unwrap<T>(result: unknown) {
  if (result instanceof Response) {
    throw new Error(`unexpected response with status ${result.status}`);
  }
  const wrapped = result as {
    data: T;
    init: { status?: number; headers?: Record<string, string> } | null;
  };
  return {
    data: wrapped.data,
    status: wrapped.init?.status ?? 200,
    headers: wrapped.init?.headers ?? {},
  };
}
