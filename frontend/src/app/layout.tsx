import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "GridGuard — Autonomous Load Governor & Machine-Health Console",
  description:
    "Real-time electrical load governance, machine-health anomaly detection, and human-in-the-loop safety console.",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en" className="dark">
      <body className="min-h-screen bg-background font-sans text-foreground antialiased selection:bg-primary/25">
        {children}
      </body>
    </html>
  );
}
