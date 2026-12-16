import "@fontsource-variable/inter";
import "./styles.css";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";

import { RequireUser } from "./auth";
import { Home } from "./pages/Home";
import { IpoWorkspace } from "./pages/IpoWorkspace";
import { Landing } from "./pages/Landing";
import { Learning } from "./pages/Learning";
import { QuickCheck } from "./pages/QuickCheck";
import { SignIn } from "./pages/SignIn";
import { ApiError } from "./api";

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      retry: (count, err) => !(err instanceof ApiError && err.status < 500) && count < 2,
      refetchOnWindowFocus: false,
    },
  },
});

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <Routes>
          <Route path="/" element={<Landing />} />
          <Route path="/signin" element={<SignIn />} />
          <Route element={<RequireUser />}>
            <Route path="/ipos" element={<Home />} />
            <Route path="/ipos/:ipoId/*" element={<IpoWorkspace />} />
            <Route path="/quick" element={<QuickCheck />} />
            <Route path="/quick/:ipoId" element={<QuickCheck />} />
            <Route path="/learning" element={<Learning />} />
          </Route>
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </BrowserRouter>
    </QueryClientProvider>
  </StrictMode>,
);
