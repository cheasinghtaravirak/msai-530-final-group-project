import { IconCompass, IconLock } from "@tabler/icons-react";
import { Navigate, Route, Routes } from "react-router-dom";

import { useAuth } from "./auth/AuthContext";
import { RequireRole } from "./auth/RequireRole";
import { homePath } from "./auth/roles";
import { BranchDashboard } from "./features/branch/BranchDashboard";
import { ForecastPage } from "./features/branch/ForecastPage";
import { PurchaseOrdersPage } from "./features/branch/PurchaseOrdersPage";
import { ReorderPage } from "./features/branch/ReorderPage";
import { StockPage } from "./features/branch/StockPage";
import { BranchesPage } from "./features/hq/BranchesPage";
import { HqDashboard } from "./features/hq/HqDashboard";
import { JobsPage } from "./features/hq/JobsPage";
import { ProductsPage } from "./features/hq/ProductsPage";
import { UsersPage } from "./features/hq/UsersPage";
import { AnalystPage } from "./features/insights/AnalystPage";
import { PosPage } from "./features/pos/PosPage";
import { SalesHistoryPage, TodaysSalesPage } from "./features/sales/SalesPages";
import { AppLayout } from "./layouts/AppLayout";
import { LoginPage } from "./pages/LoginPage";
import { MessagePage } from "./pages/MessagePage";

function HomeRedirect() {
  const { user } = useAuth();
  return <Navigate to={user ? homePath(user) : "/login"} replace />;
}

export function App() {
  return (
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      <Route
        element={
          <RequireRole>
            <AppLayout />
          </RequireRole>
        }
      >
        <Route index element={<HomeRedirect />} />
        <Route
          path="hq"
          element={
            <RequireRole roles={["HQ_ADMIN"]}>
              <HqDashboard />
            </RequireRole>
          }
        />
        <Route
          path="hq/branches"
          element={
            <RequireRole roles={["HQ_ADMIN"]}>
              <BranchesPage />
            </RequireRole>
          }
        />
        <Route
          path="hq/users"
          element={
            <RequireRole roles={["HQ_ADMIN"]}>
              <UsersPage />
            </RequireRole>
          }
        />
        <Route
          path="hq/products"
          element={
            <RequireRole roles={["HQ_ADMIN"]}>
              <ProductsPage />
            </RequireRole>
          }
        />
        <Route
          path="hq/jobs"
          element={
            <RequireRole roles={["HQ_ADMIN"]}>
              <JobsPage />
            </RequireRole>
          }
        />
        <Route
          path="branch"
          element={
            <RequireRole roles={["HQ_ADMIN", "BRANCH_MANAGER"]}>
              <BranchDashboard />
            </RequireRole>
          }
        />
        <Route
          path="branch/stock"
          element={
            <RequireRole roles={["BRANCH_MANAGER"]}>
              <StockPage />
            </RequireRole>
          }
        />
        <Route
          path="branch/reorders"
          element={
            <RequireRole roles={["BRANCH_MANAGER"]}>
              <ReorderPage />
            </RequireRole>
          }
        />
        <Route
          path="branch/purchase-orders"
          element={
            <RequireRole roles={["BRANCH_MANAGER"]}>
              <PurchaseOrdersPage />
            </RequireRole>
          }
        />
        <Route
          path="analyst"
          element={
            <RequireRole roles={["HQ_ADMIN", "BRANCH_MANAGER"]}>
              <AnalystPage />
            </RequireRole>
          }
        />
        <Route
          path="branch/forecast"
          element={
            <RequireRole roles={["BRANCH_MANAGER"]}>
              <ForecastPage />
            </RequireRole>
          }
        />
        <Route
          path="branch/sales"
          element={
            <RequireRole roles={["BRANCH_MANAGER"]}>
              <SalesHistoryPage />
            </RequireRole>
          }
        />
        <Route
          path="pos"
          element={
            <RequireRole roles={["BRANCH_MANAGER", "CASHIER"]}>
              <PosPage />
            </RequireRole>
          }
        />
        <Route
          path="pos/sales"
          element={
            <RequireRole roles={["BRANCH_MANAGER", "CASHIER"]}>
              <TodaysSalesPage />
            </RequireRole>
          }
        />
        <Route
          path="no-access"
          element={<MessagePage icon={IconLock} title="No access" text="Your account has no role for this page." />}
        />
        <Route
          path="*"
          element={<MessagePage icon={IconCompass} title="Page not found" text="This page does not exist." />}
        />
      </Route>
    </Routes>
  );
}
