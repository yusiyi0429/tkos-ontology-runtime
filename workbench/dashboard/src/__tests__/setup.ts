import "@testing-library/jest-dom/vitest"
import { configure } from "@testing-library/react"

// The 1000 ms default for waitFor/findBy flakes on slow CI runners; stay under
// vitest's 5000 ms test timeout so a real stall still reports the assertion.
configure({ asyncUtilTimeout: 4000 })

// jsdom does not implement matchMedia; desktop layout is the default in tests.
if (!window.matchMedia) {
  window.matchMedia = ((query: string) => ({
    matches: query.includes("min-width: 1024px"),
    media: query,
    onchange: null,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
    addListener: () => undefined,
    removeListener: () => undefined,
    dispatchEvent: () => false,
  })) as unknown as typeof window.matchMedia
}
