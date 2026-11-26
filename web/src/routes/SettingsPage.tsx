import { Link } from '@tanstack/react-router';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { useSettingsState } from '@/lib/queries';

export function SettingsPage() {
  const { data } = useSettingsState();

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <Badge variant="outline" className="font-tabular">
            Route 9 · /settings
          </Badge>
          <h1 className="mt-2 font-display text-2xl font-bold text-kopi sm:text-3xl">
            Outlets, Menu Economics &amp; User Roles
          </h1>
          <p className="mt-1 font-tabular text-sm text-pass">
            Outlets: {data.outlets.length} · Menu SKUs: {data.items.length} · Team Members: {data.teamMembers.length}
          </p>
        </div>
        <Button asChild variant="outline">
          <Link to="/today">Back to /today</Link>
        </Button>
      </div>

      <Card>
        <CardHeader>
          <CardTitle className="font-display text-xl">
            M5 Economics &amp; Outlet Config Scope
          </CardTitle>
        </CardHeader>
        <CardContent className="text-sm text-pass">
          Live <span className="font-tabular">Cu / Co / CR</span> unit cost editing with{' '}
          <span className="font-tabular">sisa:settings</span> persistence and instant{' '}
          <span className="font-tabular">Q*</span> re-projection across <span className="font-tabular">/today</span> and{' '}
          <span className="font-tabular">/forecasts</span> arrives in Milestone M5.
        </CardContent>
      </Card>
    </div>
  );
}
