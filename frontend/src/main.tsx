import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import { App } from "./App";
import { applyTheme } from "./prefs";
import "./styles.css";

applyTheme();
createRoot(document.getElementById("root")!).render(<BrowserRouter><App /></BrowserRouter>);
