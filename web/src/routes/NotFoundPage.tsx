import { Link } from '@tanstack/react-router';
import { ArrowLeft, ChefHat, ClipboardList } from 'lucide-react';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';

export function NotFoundPage() {
  return (
    <div className="flex min-h-screen flex-col overflow-x-hidden bg-marble text-kopi">
      <header className="border-b border-kopi/15 bg-kopi text-marble">
        <div className="mx-auto flex h-16 max-w-7xl items-center justify-between gap-4 px-4 sm:px-6 lg:px-8">
          <Link
            to="/"
            className="inline-flex items-center gap-2 font-display text-xl font-bold tracking-tight text-marble hover:text-amber"
          >
            <span className="inline-flex h-8 w-8 items-center justify-center rounded-md bg-amber text-kopi">
              <ChefHat className="h-4 w-4" aria-hidden="true" />
            </span>
            <span>SISA</span>
          </Link>
          <span className="font-tabular text-xs font-medium text-marble/80">
            Asia/Kuala_Lumpur (MYT) · MYR
          </span>
        </div>
      </header>

      <main className="mx-auto flex w-full max-w-2xl flex-1 items-center px-4 py-16 sm:px-6">
        <Card className="w-full border-kopi/20 bg-porcelain">
          <CardHeader className="space-y-3">
            <Badge variant="outline" className="font-tabular w-fit">
              404 · ROUTE NOT FOUND
            </Badge>
            <CardTitle className="font-display text-3xl font-bold text-kopi">
              Page not found (404)
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-6">
            <p className="text-sm leading-relaxed text-pass sm:text-base">
              This route is not part of Sisa&apos;s demand forecasting or outlet prep console.
              Return to the public overview or jump straight into today&apos;s MYT kitchen prep
              list.
            </p>
            <div className="flex flex-wrap gap-3">
              <Button asChild size="lg" className="min-h-12 min-w-12">
                <Link to="/">
                  <ArrowLeft className="h-4 w-4" aria-hidden="true" />
                  <span>Back to Home (/)</span>
                </Link>
              </Button>
              <Button asChild variant="outline" size="lg" className="min-h-12 min-w-12">
                <Link to="/today">
                  <ClipboardList className="h-4 w-4" aria-hidden="true" />
                  <span>Open /today Prep List</span>
                </Link>
              </Button>
            </div>
          </CardContent>
        </Card>
      </main>
    </div>
  );
}
