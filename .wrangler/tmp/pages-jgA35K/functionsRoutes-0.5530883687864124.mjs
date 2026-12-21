import { onRequestGet as __api_clicks_js_onRequestGet } from "C:\\Users\\bryan\\Documents\\civics\\functions\\api\\clicks.js"
import { onRequestGet as __api_health_js_onRequestGet } from "C:\\Users\\bryan\\Documents\\civics\\functions\\api\\health.js"
import { onRequestGet as __api_intake_js_onRequestGet } from "C:\\Users\\bryan\\Documents\\civics\\functions\\api\\intake.js"
import { onRequestPatch as __api_intake_js_onRequestPatch } from "C:\\Users\\bryan\\Documents\\civics\\functions\\api\\intake.js"
import { onRequestPost as __api_intake_js_onRequestPost } from "C:\\Users\\bryan\\Documents\\civics\\functions\\api\\intake.js"
import { onRequestPost as __api_subscribe_js_onRequestPost } from "C:\\Users\\bryan\\Documents\\civics\\functions\\api\\subscribe.js"
import { onRequestGet as __api_subscribers_js_onRequestGet } from "C:\\Users\\bryan\\Documents\\civics\\functions\\api\\subscribers.js"
import { onRequestGet as __api_unsubscribe_js_onRequestGet } from "C:\\Users\\bryan\\Documents\\civics\\functions\\api\\unsubscribe.js"
import { onRequestPost as __api_unsubscribe_js_onRequestPost } from "C:\\Users\\bryan\\Documents\\civics\\functions\\api\\unsubscribe.js"
import { onRequestGet as __go__slug__js_onRequestGet } from "C:\\Users\\bryan\\Documents\\civics\\functions\\go\\[slug].js"

export const routes = [
    {
      routePath: "/api/clicks",
      mountPath: "/api",
      method: "GET",
      middlewares: [],
      modules: [__api_clicks_js_onRequestGet],
    },
  {
      routePath: "/api/health",
      mountPath: "/api",
      method: "GET",
      middlewares: [],
      modules: [__api_health_js_onRequestGet],
    },
  {
      routePath: "/api/intake",
      mountPath: "/api",
      method: "GET",
      middlewares: [],
      modules: [__api_intake_js_onRequestGet],
    },
  {
      routePath: "/api/intake",
      mountPath: "/api",
      method: "PATCH",
      middlewares: [],
      modules: [__api_intake_js_onRequestPatch],
    },
  {
      routePath: "/api/intake",
      mountPath: "/api",
      method: "POST",
      middlewares: [],
      modules: [__api_intake_js_onRequestPost],
    },
  {
      routePath: "/api/subscribe",
      mountPath: "/api",
      method: "POST",
      middlewares: [],
      modules: [__api_subscribe_js_onRequestPost],
    },
  {
      routePath: "/api/subscribers",
      mountPath: "/api",
      method: "GET",
      middlewares: [],
      modules: [__api_subscribers_js_onRequestGet],
    },
  {
      routePath: "/api/unsubscribe",
      mountPath: "/api",
      method: "GET",
      middlewares: [],
      modules: [__api_unsubscribe_js_onRequestGet],
    },
  {
      routePath: "/api/unsubscribe",
      mountPath: "/api",
      method: "POST",
      middlewares: [],
      modules: [__api_unsubscribe_js_onRequestPost],
    },
  {
      routePath: "/go/:slug",
      mountPath: "/go",
      method: "GET",
      middlewares: [],
      modules: [__go__slug__js_onRequestGet],
    },
  ]