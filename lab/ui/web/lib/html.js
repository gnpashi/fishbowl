// Preact with htm: components written as tagged templates, no build step. Preact escapes
// every value it puts in the page, so agent-written text is always text (never HTML).
import { createContext, Fragment, h, render } from "../vendor/preact.js";
import {
  useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState,
} from "../vendor/hooks.js";
import htm from "../vendor/htm.js";

export const html = htm.bind(h);
export {
  createContext, Fragment, h, render,
  useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState,
};
