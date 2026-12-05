import { createContext, useContext, type ReactNode } from "react";
import { createPortal } from "react-dom";

export const NavigationActionHost = createContext<HTMLDivElement | null>(null);

export function NavigationAction({ children }: { children: ReactNode }) {
  const host = useContext(NavigationActionHost);
  return host ? createPortal(children, host) : null;
}
