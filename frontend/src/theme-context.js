import {createContext, useContext} from "react";

export const ThemeContext = createContext(null);

/** Read the appearance preference from the application provider. */
export function useTheme() {
    const value = useContext(ThemeContext);
    if (!value) throw new Error("useTheme must be used inside ThemeProvider.");
    return value;
}
