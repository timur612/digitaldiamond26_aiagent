import type { Metadata } from "next";
import type { ReactNode } from "react";
import { Workspace } from "@/components/workspace";
import "@fontsource-variable/inter";
import "./globals.css";

export const metadata: Metadata = {
  title: "Lectra AI — рабочее пространство преподавателя",
  description: "Расписание занятий, учебные материалы и AI-ассистент преподавателя.",
};

const themeScript = "try{const t=localStorage.getItem('lectra-theme');document.documentElement.dataset.theme=t==='dark'||(!t&&matchMedia('(prefers-color-scheme: dark)').matches)?'dark':'light'}catch{}";

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="ru" suppressHydrationWarning>
      <head><script dangerouslySetInnerHTML={{ __html: themeScript }} /></head>
      <body><Workspace />{children}</body>
    </html>
  );
}
