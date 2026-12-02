// Pruebas de las funciones puras de app/static/js/router.js (slug, rutas, enlaces antiguos).
// Uso: node tests/router_test.mjs
import { slugify, pagePath, parsePath, legacyHashPath, internalTarget } from "../app/static/js/router.js";

const ID = "3f2a9c1e-5b7d-4a8f-9e0b-1c2d3e4f5a6b";
const HEX = ID.replace(/-/g, "");
const BLOCK = "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d";
let failed = 0;
let total = 0;
function check(name, actual, expected) {
  total += 1;
  const ok = JSON.stringify(actual) === JSON.stringify(expected);
  if (!ok) failed += 1;
  console.log(`${ok ? "PASS" : "FAIL"} ${name}${ok ? "" : `  -> ${JSON.stringify(actual)} != ${JSON.stringify(expected)}`}`);
}
const at = (href, base = "http://localhost:8100/p/x-" + HEX) => new URL(href, base);
const loc = new URL("http://localhost:8100/p/x-" + HEX);

check("slug: acentos, eñe y emoji", slugify("Mi plan de trabajo: Ñandú 🚀 ¡ya!"), "mi-plan-de-trabajo-nandu-ya");
check("slug: vacío → sin-titulo", slugify("   "), "sin-titulo");
check("slug: solo símbolos → sin-titulo", slugify("🚀✨ <>"), "sin-titulo");
check("slug: null → sin-titulo", slugify(null), "sin-titulo");
check("slug: sin HTML ni comillas", slugify(`<img src=x onerror="alert(1)">`), "img-src-x-onerror-alert-1");
check("slug: máx. 60 y sin guion final", slugify("a".repeat(59) + " bbbb").length <= 60 && !slugify("a".repeat(59) + " bbbb").endsWith("-"), true);
check("slug: solo [a-z0-9-]", /^[a-z0-9-]+$/.test(slugify("Ünïcödé — straße / Æsir")), true);
check("pagePath canónica", pagePath({ id: ID, title: "Mi plan" }), `/p/mi-plan-${HEX}`);
check("pagePath con bloque", pagePath({ id: ID, title: "" }, BLOCK), `/p/sin-titulo-${HEX}?b=${BLOCK}`);
check("pagePath ignora bloque inválido", pagePath({ id: ID, title: "x" }, "javascript:1"), `/p/x-${HEX}`);
check("pagePath id inválido → /", pagePath({ id: "../../api", title: "x" }), "/");
check("parse: slug + id", parsePath({ pathname: `/p/mi-plan-${HEX}`, search: "" }), { name: "page", pageId: ID, blockId: null });
check("parse: título obsoleto, mismo id", parsePath({ pathname: `/p/otro-nombre-viejo-${HEX}` }).pageId, ID);
check("parse: solo id", parsePath({ pathname: `/p/${HEX}` }).pageId, ID);
check("parse: UUID con guiones", parsePath({ pathname: `/p/algo-${ID}` }).pageId, ID);
check("parse: mayúsculas → minúsculas", parsePath({ pathname: `/p/X-${HEX.toUpperCase()}` }).pageId, ID);
check("parse: slug con hex no confunde", parsePath({ pathname: `/p/cafe-deadbeef-${HEX}` }).pageId, ID);
check("parse: ?b= válido", parsePath({ pathname: `/p/a-${HEX}`, search: `?b=${BLOCK}` }).blockId, BLOCK);
check("parse: ?b= inválido se ignora", parsePath({ pathname: `/p/a-${HEX}`, search: "?b=<x>" }).blockId, null);
check("parse: id corto no es página (no encontrada)", parsePath({ pathname: "/p/plan-3f2a9c1e" }).name, "invalid");
check("parse: /p/ vacío → no encontrada", parsePath({ pathname: "/p/" }).name, "invalid");
check("click: /p/ mal formada sigue siendo SPA", internalTarget(at("/p/x"), loc), "/p/x");
check("parse: /papelera", parsePath({ pathname: "/papelera" }), { name: "trash" });
check("parse: / es inicio", parsePath({ pathname: "/" }), { name: "home", known: true });
check("legacy #/p/uuid", legacyHashPath(`#/p/${ID}`), `/p/sin-titulo-${HEX}`);
check("legacy #/p/uuid?b=", legacyHashPath(`#/p/${ID}?b=${BLOCK}`), `/p/sin-titulo-${HEX}?b=${BLOCK}`);
check("legacy #/trash", legacyHashPath("#/trash"), "/papelera");
check("legacy #/ → /", legacyHashPath("#/"), "/");
check("legacy sin #/ → null", legacyHashPath("#seccion"), null);
check("legacy id malformado → /", legacyHashPath("#/p/------------------------------------"), "/");
check("click: mención #/p/uuid → ruta limpia", internalTarget(at(`#/p/${ID}`), loc), `/p/sin-titulo-${HEX}`);
check("click: /p/... mismo origen", internalTarget(at(`/p/a-${HEX}`), loc), `/p/a-${HEX}`);
check("click: /papelera", internalTarget(at("/papelera"), loc), "/papelera");
check("click: otro origen no", internalTarget(at(`https://evil.example/p/a-${HEX}`), loc), null);
check("click: //evil protocol-relative no", internalTarget(at(`//evil.example/p/a-${HEX}`), loc), null);
check("click: /api no", internalTarget(at("/api/pages/x/export"), loc), null);
check("click: /static no", internalTarget(at("/static/img/logo.svg"), loc), null);
check("click: /join no (carga completa)", internalTarget(at("/join/abcdefghijklmnopqrstuvwxyz"), loc), null);
check("click: javascript: no", internalTarget(at("javascript:alert(1)"), loc), null);
check("click: ancla simple no", internalTarget(at("#seccion"), loc), null);
console.log(`\n${total - failed}/${total} pruebas correctas`);
process.exit(failed ? 1 : 0);
