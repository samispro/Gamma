import { Badge } from "@/components/ui/badge";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";

export default function HomePage() {
  return (
    <main className="container mx-auto flex min-h-screen flex-col justify-center py-10">
      <Card>
        <CardHeader>
          <div className="flex items-center justify-between gap-4">
            <div>
              <CardTitle>GridGuard Console</CardTitle>
              <CardDescription>
                Autonomous electrical load governor and machine-health monitor
              </CardDescription>
            </div>
            <Badge variant="outline">Scaffold Ready</Badge>
          </div>
        </CardHeader>
        <CardContent>
          <p className="text-sm text-muted-foreground">
            Dashboard UI primitives and build pipeline initialized.
          </p>
        </CardContent>
      </Card>
    </main>
  );
}
