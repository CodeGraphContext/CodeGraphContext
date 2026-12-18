"""Runtime globals of JavaScript and TypeScript that a bare call can reach.

A bare call such as ``new Promise(...)``, ``setTimeout(...)`` or
``parseInt(...)`` reaches the runtime's global when the caller's file neither
imports the name nor declares it at module level. Resolving such a call by
name links it to whatever repository function happens to share the name: a
polyfill nested in another file's IIFE, or a method of an unrelated class
(#1940). The resolver makes no edge for these calls instead.

The list is curated: the constructors and callable functions of the
ECMAScript global object, and the callables of the Web platform's global
scope (WHATWG/W3C) that code calls without a receiver. A name that is not on
the list is never skipped, so user-defined names keep resolving as before.
"""

ECMASCRIPT_GLOBALS = frozenset(
    {
        # constructors
        "AggregateError", "Array", "ArrayBuffer", "AsyncDisposableStack", "BigInt",
        "BigInt64Array", "BigUint64Array", "Boolean", "DataView", "Date",
        "DisposableStack", "Error", "EvalError", "FinalizationRegistry",
        "Float16Array", "Float32Array", "Float64Array", "Function", "Int8Array",
        "Int16Array", "Int32Array", "Iterator", "Map", "Number", "Object",
        "Promise", "Proxy", "RangeError", "ReferenceError", "RegExp", "Set",
        "SharedArrayBuffer", "String", "SuppressedError", "Symbol", "SyntaxError",
        "TypeError", "URIError", "Uint8Array", "Uint8ClampedArray", "Uint16Array",
        "Uint32Array", "WeakMap", "WeakRef", "WeakSet",
        # functions
        "decodeURI", "decodeURIComponent", "encodeURI", "encodeURIComponent",
        "escape", "eval", "isFinite", "isNaN", "parseFloat", "parseInt", "unescape",
    }
)

WEB_API_GLOBALS = frozenset(
    {
        # timers and scheduling
        "setTimeout", "clearTimeout", "setInterval", "clearInterval",
        "queueMicrotask", "requestAnimationFrame", "cancelAnimationFrame",
        "requestIdleCallback", "cancelIdleCallback",
        # other global functions
        "atob", "btoa", "fetch", "structuredClone", "reportError",
        "alert", "confirm", "prompt",
        # constructors
        "AbortController", "Blob", "BroadcastChannel", "CustomEvent", "DOMException",
        "Event", "EventTarget", "File", "FileReader", "FormData", "Headers",
        "IntersectionObserver", "MessageChannel", "MutationObserver",
        "ReadableStream", "Request", "ResizeObserver", "Response", "TextDecoder",
        "TextEncoder", "TransformStream", "URL", "URLSearchParams", "WebSocket",
        "Worker", "WritableStream", "XMLHttpRequest",
    }
)

JS_RUNTIME_GLOBALS = ECMASCRIPT_GLOBALS | WEB_API_GLOBALS


def js_module_bound_names(file_data):
    """Names the file binds for all its code: module-level declarations and imports.

    Parsers record them as ``module_scope_names``. File data without that key
    (another pipeline, an older cache) falls back to every function, class and
    variable the parser did not place inside a named scope, so nothing the file
    might bind is treated as a global.
    """
    names = file_data.get("module_scope_names")
    if names is not None:
        return set(names)
    bound = set()
    for key in ("functions", "classes", "variables", "interfaces"):
        for item in file_data.get(key, []) or []:
            if item.get("name") and not item.get("context") and not item.get("class_context"):
                bound.add(item["name"])
    return bound
