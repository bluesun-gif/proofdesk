import { HealthDashboard } from "@/components/health-dashboard";

export default function HomePage() {
  const apiBase = process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000";
  const apiDocsUrl = `${apiBase.replace(/\/$/, "")}/docs`;
  return <HealthDashboard apiDocsUrl={apiDocsUrl} />;
}
