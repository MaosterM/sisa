import { useEffect, useState } from 'react';
import { Link } from '@tanstack/react-router';
import { AlertTriangle, Building2, Plus, Save, Users, Utensils } from 'lucide-react';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import {
  getDefaultSchoolGroupForState,
  getDefaultWeekendPatternForState,
  MALAYSIAN_STATES,
} from '@/data/fixtures';
import { SisaApiHttpError } from '@/lib/api';
import {
  getNowMytIsoString,
  nextUniqueSuffix,
  useSettingsState,
  useUpdateSettingsMutation,
} from '@/lib/queries';
import {
  computeNewsvendorMetrics,
  formatMyr,
  formatMytDateTime,
} from '@/lib/utils';
import type {
  MenuItem,
  MenuItemUnit,
  Outlet,
  PosProvider,
  SchoolGroup,
  TeamMember,
  UserRole,
  WeekendPattern,
} from '@/types/domain';

export function SettingsPage() {
  const { data: persisted } = useSettingsState();
  const updateSettingsMutation = useUpdateSettingsMutation();

  const [outlets, setOutlets] = useState<Outlet[]>(persisted.outlets);
  const [items, setItems] = useState<MenuItem[]>(persisted.items);
  const [teamMembers, setTeamMembers] = useState<TeamMember[]>(persisted.teamMembers);
  const [isDirty, setIsDirty] = useState(false);
  const [saveNotice, setSaveNotice] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);

  const activeChainId = persisted.outlets[0]?.chainId ?? 'chn_kopi_kawan';

  // Sync fresh API-loaded outlets/items into form state when user has no unsaved local edits
  useEffect(() => {
    if (!isDirty) {
      setOutlets(persisted.outlets);
      setItems(persisted.items);
      setTeamMembers(persisted.teamMembers);
    }
  }, [isDirty, persisted.items, persisted.outlets, persisted.teamMembers, persisted.updatedAtMyt]);

  const handleSaveAll = async (sourceLabel = 'All settings') => {
    setSaveError(null);
    try {
      const saved = await updateSettingsMutation.mutateAsync((current) => ({
        ...current,
        outlets,
        items,
        teamMembers,
      }));
      setOutlets(saved.outlets);
      setItems(saved.items);
      setTeamMembers(saved.teamMembers);
      setIsDirty(false);
      setSaveNotice(
        `${sourceLabel} saved (${formatMytDateTime(saved.updatedAtMyt)}). Updated /waste MYR loss, /forecasts CR/Q*, and /today prep targets.`,
      );
    } catch (err) {
      setSaveNotice(null);
      if (err instanceof SisaApiHttpError) {
        setSaveError(err.detail);
      } else {
        setSaveError(err instanceof Error ? err.message : 'Failed to save settings.');
      }
    }
  };

  const handleOutletChange = (
    outletId: string,
    patch: Partial<Outlet>,
  ) => {
    setIsDirty(true);
    setOutlets((prev) =>
      prev.map((o) => (o.outletId === outletId ? { ...o, ...patch } : o)),
    );
  };

  const handleOutletStateChange = (outletId: string, newState: string) => {
    handleOutletChange(outletId, {
      state: newState,
      schoolGroup: getDefaultSchoolGroupForState(newState),
      weekendPattern: getDefaultWeekendPatternForState(newState),
    });
  };

  const handleAddOutlet = () => {
    setIsDirty(true);
    const idx = outlets.length + 1;
    const nowMyt = getNowMytIsoString();
    const newOutlet: Outlet = {
      outletId: `out_custom_${nextUniqueSuffix()}`,
      chainId: activeChainId,
      code: `OUT-${String(idx).padStart(2, '0')}`,
      name: `New Kopitiam Outlet ${idx}`,
      state: 'Selangor',
      weekendPattern: 'SAT_SUN',
      schoolGroup: 'B',
      timezone: 'Asia/Kuala_Lumpur',
      businessDayCutoffHour: 0,
      halalStatus: 'halal_certified',
      operatingHours: { openHour: 6, closeHour: 22, is24h: false },
      stations: ['Kopi Bar', 'Toast & Egg', 'Hot Kitchen', 'Pastry Counter'],
      posProvider: 'storehub',
      isActive: true,
      updatedAt: nowMyt,
    };
    setOutlets((prev) => [...prev, newOutlet]);
  };

  const handleItemChange = (itemId: string, patch: Partial<MenuItem>) => {
    setIsDirty(true);
    setItems((prev) =>
      prev.map((item) => {
        if (item.itemId !== itemId) return item;
        const merged = { ...item, ...patch };
        const econ = computeNewsvendorMetrics({
          sellingPriceMyr: merged.sellingPriceMyr,
          unitCostMyr: merged.unitCostMyr,
          disposalCostMyr: merged.disposalCostMyr,
          salvageValueMyr: merged.salvageValueMyr,
        });
        return {
          ...merged,
          marginCuMyr: econ.cu,
          wasteCostCoMyr: econ.co,
          criticalRatio: econ.criticalRatio,
        };
      }),
    );
  };

  const handleAddMenuItem = () => {
    setIsDirty(true);
    const idx = items.length + 1;
    const nowMyt = getNowMytIsoString();
    const econ = computeNewsvendorMetrics({
      sellingPriceMyr: 4.5,
      unitCostMyr: 1.5,
      disposalCostMyr: 0,
      salvageValueMyr: 0,
    });
    const newItem: MenuItem = {
      itemId: `itm_custom_${nextUniqueSuffix()}`,
      chainId: activeChainId,
      skuCode: `CUS-0${idx}`,
      name: `Seasonal Kuih Batch ${idx}`,
      category: 'pastry',
      station: 'Pastry Counter',
      unit: 'pcs',
      unitWeightKg: 0.08,
      batchSize: 4,
      shelfLifeHours: 2,
      unitCostMyr: 1.5,
      sellingPriceMyr: 4.5,
      disposalCostMyr: 0,
      salvageValueMyr: 0,
      marginCuMyr: econ.cu,
      wasteCostCoMyr: econ.co,
      criticalRatio: econ.criticalRatio,
      posAliases: [],
      outletOverrides: {},
      isActive: true,
      updatedAt: nowMyt,
    };
    setItems((prev) => [...prev, newItem]);
  };

  const handleMemberChange = (userId: string, patch: Partial<TeamMember>) => {
    setIsDirty(true);
    setTeamMembers((prev) =>
      prev.map((m) => (m.userId === userId ? { ...m, ...patch } : m)),
    );
  };

  const handleAddTeamMember = () => {
    setIsDirty(true);
    const idx = teamMembers.length + 1;
    setTeamMembers((prev) => [
      ...prev,
      {
        userId: `usr_custom_${nextUniqueSuffix()}`,
        name: `Outlet Lead ${idx}`,
        email: `lead${idx}@kopikawan.my`,
        role: 'supervisor',
        assignedOutlets: [outlets[0]?.outletId ?? 'out_bangsar_01'],
      },
    ]);
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <Badge variant="outline" className="font-tabular">
            Route 9 · /settings
          </Badge>
          <h1 className="mt-2 font-display text-2xl font-bold text-kopi sm:text-3xl">
            Outlets, Menu Economics &amp; User Roles
          </h1>
          <p className="mt-1 text-sm text-pass">
            Configure Malaysian state holiday/weekend calendars, Newsvendor{' '}
            <span className="font-tabular">Cu / Co / CR</span> unit economics, and role
            access. Changes persist to <span className="font-tabular">sisa:settings</span>.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Button asChild variant="outline">
            <Link to="/waste">Check /waste</Link>
          </Button>
          <Button asChild variant="outline">
            <Link to="/forecasts">Check /forecasts</Link>
          </Button>
          <Button
            type="button"
            onClick={() => handleSaveAll('All settings')}
            disabled={updateSettingsMutation.isPending}
            data-testid="save-all-settings-btn"
          >
            <Save className="h-4 w-4" aria-hidden="true" />
            <span>Save Settings</span>
          </Button>
        </div>
      </div>

      {saveNotice && (
        <div
          role="status"
          className="rounded-xl border border-pandan/40 bg-pandan/10 px-4 py-3 text-sm font-semibold text-pandan"
        >
          {saveNotice}
        </div>
      )}

      {saveError && (
        <Alert variant="destructive" role="alert" data-testid="settings-error-alert">
          <AlertTriangle className="h-4 w-4" aria-hidden="true" />
          <AlertTitle>Settings Save Rejected</AlertTitle>
          <AlertDescription>{saveError}</AlertDescription>
        </Alert>
      )}

      <Tabs defaultValue="economics">
        <TabsList>
          <TabsTrigger value="economics">
            <Utensils className="mr-2 h-4 w-4" aria-hidden="true" />
            Menu Items &amp; Cu/Co ({items.length})
          </TabsTrigger>
          <TabsTrigger value="outlets">
            <Building2 className="mr-2 h-4 w-4" aria-hidden="true" />
            Outlets &amp; Holidays ({outlets.length})
          </TabsTrigger>
          <TabsTrigger value="roles">
            <Users className="mr-2 h-4 w-4" aria-hidden="true" />
            User Roles ({teamMembers.length})
          </TabsTrigger>
        </TabsList>

        {/* Tab 1: Menu Items & Live Newsvendor Cu / Co / CR */}
        <TabsContent value="economics" className="space-y-4 pt-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="text-sm text-pass">
              Adjusting unit costs immediately updates <span className="font-tabular">/waste</span>{' '}
              MYR loss, <span className="font-tabular">/forecasts</span> CR/Q*, and{' '}
              <span className="font-tabular">/today</span> prep targets upon save.
            </p>
            <div className="flex flex-wrap gap-2">
              <Button type="button" variant="outline" onClick={handleAddMenuItem}>
                <Plus className="h-4 w-4" aria-hidden="true" />
                <span>Add Menu Item</span>
              </Button>
              <Button
                type="button"
                onClick={() => handleSaveAll('Item economics')}
                data-testid="save-economics-btn"
              >
                <Save className="h-4 w-4" aria-hidden="true" />
                <span>Save Item Economics</span>
              </Button>
            </div>
          </div>

          <div className="grid gap-4">
            {items.map((item) => {
              const econ = computeNewsvendorMetrics({
                sellingPriceMyr: item.sellingPriceMyr,
                unitCostMyr: item.unitCostMyr,
                disposalCostMyr: item.disposalCostMyr,
                salvageValueMyr: item.salvageValueMyr,
              });
              const rawCo =
                item.unitCostMyr + item.disposalCostMyr - item.salvageValueMyr;
              const hasZeroOrNegCo = rawCo <= 0;

              return (
                <Card key={item.itemId} data-testid={`item-settings-card-${item.itemId}`}>
                  <CardHeader className="pb-3">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div>
                        <CardTitle className="text-base font-bold text-kopi">
                          {item.name}
                        </CardTitle>
                        <CardDescription className="font-tabular">
                          SKU {item.skuCode} · {item.station} · {item.unit}
                        </CardDescription>
                      </div>
                      <div className="flex flex-wrap items-center gap-2">
                        <Badge
                          variant={econ.hasNegativeMargin ? 'destructive' : 'default'}
                          className="font-tabular"
                        >
                          Cu {formatMyr(econ.cu)}
                        </Badge>
                        <Badge variant="outline" className="font-tabular">
                          Co {formatMyr(econ.co)}
                        </Badge>
                        <Badge
                          variant={econ.hasNegativeMargin ? 'warning' : 'dark'}
                          className="font-tabular"
                          data-testid={`item-cr-${item.itemId}`}
                        >
                          CR {econ.criticalRatio.toFixed(4)}
                        </Badge>
                      </div>
                    </div>
                  </CardHeader>

                  <CardContent className="space-y-3">
                    <div className="grid gap-3 sm:grid-cols-3 lg:grid-cols-6">
                      <div className="space-y-1">
                        <label
                          htmlFor={`price-${item.itemId}`}
                          className="text-xs font-semibold text-pass"
                        >
                          Selling Price (RM)
                        </label>
                        <Input
                          id={`price-${item.itemId}`}
                          type="number"
                          step="0.05"
                          min="0"
                          value={item.sellingPriceMyr}
                          onChange={(e) =>
                            handleItemChange(item.itemId, {
                              sellingPriceMyr: Number(e.target.value),
                            })
                          }
                          className="font-tabular"
                        />
                      </div>

                      <div className="space-y-1">
                        <label
                          htmlFor={`cost-${item.itemId}`}
                          className="text-xs font-semibold text-pass"
                        >
                          Unit Cost (RM)
                        </label>
                        <Input
                          id={`cost-${item.itemId}`}
                          type="number"
                          step="0.05"
                          min="0"
                          value={item.unitCostMyr}
                          onChange={(e) =>
                            handleItemChange(item.itemId, {
                              unitCostMyr: Number(e.target.value),
                            })
                          }
                          className="font-tabular"
                        />
                      </div>

                      <div className="space-y-1">
                        <label
                          htmlFor={`disposal-${item.itemId}`}
                          className="text-xs font-semibold text-pass"
                        >
                          Disposal Cost (RM)
                        </label>
                        <Input
                          id={`disposal-${item.itemId}`}
                          type="number"
                          step="0.05"
                          min="0"
                          value={item.disposalCostMyr}
                          onChange={(e) =>
                            handleItemChange(item.itemId, {
                              disposalCostMyr: Number(e.target.value),
                            })
                          }
                          className="font-tabular"
                        />
                      </div>

                      <div className="space-y-1">
                        <label
                          htmlFor={`salvage-${item.itemId}`}
                          className="text-xs font-semibold text-pass"
                        >
                          Salvage Value (RM)
                        </label>
                        <Input
                          id={`salvage-${item.itemId}`}
                          type="number"
                          step="0.05"
                          min="0"
                          value={item.salvageValueMyr}
                          onChange={(e) =>
                            handleItemChange(item.itemId, {
                              salvageValueMyr: Number(e.target.value),
                            })
                          }
                          className="font-tabular"
                        />
                      </div>

                      <div className="space-y-1">
                        <label
                          htmlFor={`batch-${item.itemId}`}
                          className="text-xs font-semibold text-pass"
                        >
                          Batch Size ({item.unit})
                        </label>
                        <Input
                          id={`batch-${item.itemId}`}
                          type="number"
                          step="1"
                          min="1"
                          value={item.batchSize}
                          onChange={(e) =>
                            handleItemChange(item.itemId, {
                              batchSize: Math.max(1, Math.round(Number(e.target.value) || 1)),
                            })
                          }
                          className="font-tabular"
                        />
                      </div>

                      <div className="space-y-1">
                        <span className="block text-xs font-semibold text-pass">
                          Unit
                        </span>
                        <Select
                          value={item.unit}
                          onValueChange={(val) =>
                            handleItemChange(item.itemId, { unit: val as MenuItemUnit })
                          }
                        >
                          <SelectTrigger aria-label={`Unit for ${item.name}`}>
                            <SelectValue />
                          </SelectTrigger>
                          <SelectContent>
                            <SelectItem value="pcs">pcs</SelectItem>
                            <SelectItem value="cups">cups</SelectItem>
                            <SelectItem value="portions">portions</SelectItem>
                            <SelectItem value="bowls">bowls</SelectItem>
                          </SelectContent>
                        </Select>
                      </div>
                    </div>

                    {econ.hasNegativeMargin && (
                      <Alert variant="destructive" role="alert">
                        <AlertTriangle className="h-4 w-4" aria-hidden="true" />
                        <AlertTitle>Zero or Negative Underage Margin (Cu &lt;= 0)</AlertTitle>
                        <AlertDescription>
                          Selling price ({formatMyr(item.sellingPriceMyr)}) does not exceed unit
                          cost ({formatMyr(item.unitCostMyr)}). Critical Ratio is safely
                          guarded at <span className="font-tabular font-bold">0.5000</span>{' '}
                          (P50 fallback).
                        </AlertDescription>
                      </Alert>
                    )}

                    {hasZeroOrNegCo && (
                      <Alert variant="warning" role="status">
                        <AlertTriangle className="h-4 w-4" aria-hidden="true" />
                        <AlertTitle>Overage Cost Floored (Co &lt;= 0)</AlertTitle>
                        <AlertDescription>
                          Salvage value offsets full unit cost; <span className="font-tabular">Co</span>{' '}
                          is floored to <span className="font-tabular font-bold">RM 0.01</span>{' '}
                          and <span className="font-tabular">CR</span> is clamped to{' '}
                          <span className="font-tabular font-bold">&lt;= 0.9900</span>.
                        </AlertDescription>
                      </Alert>
                    )}
                  </CardContent>
                </Card>
              );
            })}
          </div>
        </TabsContent>

        {/* Tab 2: Malaysian Outlets, State Holidays & Weekend Pattern */}
        <TabsContent value="outlets" className="space-y-4 pt-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="text-sm text-pass">
              Configure each outlet&apos;s Malaysian state holiday group (KPM Group A/B) and
              weekend demand regime (<span className="font-tabular">SAT_SUN</span> vs{' '}
              <span className="font-tabular">FRI_SAT</span>).
            </p>
            <div className="flex flex-wrap gap-2">
              <Button type="button" variant="outline" onClick={handleAddOutlet}>
                <Plus className="h-4 w-4" aria-hidden="true" />
                <span>Add Outlet</span>
              </Button>
              <Button type="button" onClick={() => handleSaveAll('Outlets')}>
                <Save className="h-4 w-4" aria-hidden="true" />
                <span>Save Outlets</span>
              </Button>
            </div>
          </div>

          <div className="grid gap-4">
            {outlets.map((outlet) => (
              <Card key={outlet.outletId} data-testid={`outlet-card-${outlet.outletId}`}>
                <CardContent className="grid gap-3 p-4 sm:grid-cols-2 lg:grid-cols-5">
                  <div className="space-y-1">
                    <label
                      htmlFor={`outlet-name-${outlet.outletId}`}
                      className="text-xs font-semibold text-pass"
                    >
                      Outlet Name
                    </label>
                    <Input
                      id={`outlet-name-${outlet.outletId}`}
                      value={outlet.name}
                      onChange={(e) =>
                        handleOutletChange(outlet.outletId, { name: e.target.value })
                      }
                    />
                  </div>

                  <div className="space-y-1">
                    <span className="block text-xs font-semibold text-pass">
                      Malaysian State
                    </span>
                    <Select
                      value={outlet.state}
                      onValueChange={(val) =>
                        handleOutletStateChange(outlet.outletId, val)
                      }
                    >
                      <SelectTrigger aria-label={`State for ${outlet.name}`}>
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        {MALAYSIAN_STATES.map((s) => (
                          <SelectItem key={s.state} value={s.state}>
                            {s.state}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </div>

                  <div className="space-y-1">
                    <span className="block text-xs font-semibold text-pass">
                      KPM School Holiday Group
                    </span>
                    <Select
                      value={outlet.schoolGroup}
                      onValueChange={(val) =>
                        handleOutletChange(outlet.outletId, {
                          schoolGroup: val as SchoolGroup,
                        })
                      }
                    >
                      <SelectTrigger aria-label={`School group for ${outlet.name}`}>
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="A">Group A (Kelantan/Terengganu/Kedah)</SelectItem>
                        <SelectItem value="B">Group B (Rest of Malaysia)</SelectItem>
                      </SelectContent>
                    </Select>
                  </div>

                  <div className="space-y-1">
                    <span className="block text-xs font-semibold text-pass">
                      Weekend Pattern
                    </span>
                    <Select
                      value={outlet.weekendPattern}
                      onValueChange={(val) =>
                        handleOutletChange(outlet.outletId, {
                          weekendPattern: val as WeekendPattern,
                        })
                      }
                    >
                      <SelectTrigger aria-label={`Weekend pattern for ${outlet.name}`}>
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="SAT_SUN">SAT_SUN (Sat–Sun)</SelectItem>
                        <SelectItem value="FRI_SAT">FRI_SAT (Fri–Sat)</SelectItem>
                      </SelectContent>
                    </Select>
                  </div>

                  <div className="space-y-1">
                    <span className="block text-xs font-semibold text-pass">
                      POS Integration
                    </span>
                    <Select
                      value={outlet.posProvider}
                      onValueChange={(val) =>
                        handleOutletChange(outlet.outletId, {
                          posProvider: val as PosProvider,
                        })
                      }
                    >
                      <SelectTrigger aria-label={`POS provider for ${outlet.name}`}>
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="storehub">StoreHub</SelectItem>
                        <SelectItem value="feedme">FeedMe</SelectItem>
                        <SelectItem value="qashier">Qashier</SelectItem>
                        <SelectItem value="loyverse">Loyverse</SelectItem>
                        <SelectItem value="csv">CSV</SelectItem>
                      </SelectContent>
                    </Select>
                  </div>
                </CardContent>
              </Card>
            ))}
          </div>
        </TabsContent>

        {/* Tab 3: Team Member Roles */}
        <TabsContent value="roles" className="space-y-4 pt-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="text-sm text-pass">
              Assign permissions across <span className="font-semibold text-kopi">HQ Ops</span>,{' '}
              <span className="font-semibold text-kopi">Outlet Supervisor</span>, and{' '}
              <span className="font-semibold text-kopi">Data Scientist / Admin</span>.
            </p>
            <div className="flex flex-wrap gap-2">
              <Button type="button" variant="outline" onClick={handleAddTeamMember}>
                <Plus className="h-4 w-4" aria-hidden="true" />
                <span>Add Team Member</span>
              </Button>
              <Button type="button" onClick={() => handleSaveAll('User roles')}>
                <Save className="h-4 w-4" aria-hidden="true" />
                <span>Save Roles</span>
              </Button>
            </div>
          </div>

          <div className="grid gap-3">
            {teamMembers.map((member) => (
              <Card key={member.userId}>
                <CardContent className="grid gap-3 p-4 sm:grid-cols-3">
                  <div className="space-y-1">
                    <label
                      htmlFor={`member-name-${member.userId}`}
                      className="text-xs font-semibold text-pass"
                    >
                      Name
                    </label>
                    <Input
                      id={`member-name-${member.userId}`}
                      value={member.name}
                      onChange={(e) =>
                        handleMemberChange(member.userId, { name: e.target.value })
                      }
                    />
                  </div>

                  <div className="space-y-1">
                    <label
                      htmlFor={`member-email-${member.userId}`}
                      className="text-xs font-semibold text-pass"
                    >
                      Email
                    </label>
                    <Input
                      id={`member-email-${member.userId}`}
                      type="email"
                      value={member.email}
                      onChange={(e) =>
                        handleMemberChange(member.userId, { email: e.target.value })
                      }
                    />
                  </div>

                  <div className="space-y-1">
                    <span className="block text-xs font-semibold text-pass">
                      Role
                    </span>
                    <Select
                      value={member.role}
                      onValueChange={(val) =>
                        handleMemberChange(member.userId, { role: val as UserRole })
                      }
                    >
                      <SelectTrigger aria-label={`Role for ${member.name}`}>
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="hq_ops">HQ Ops</SelectItem>
                        <SelectItem value="supervisor">Outlet Supervisor</SelectItem>
                        <SelectItem value="ds_admin">Data Scientist / Admin</SelectItem>
                      </SelectContent>
                    </Select>
                  </div>
                </CardContent>
              </Card>
            ))}
          </div>
        </TabsContent>
      </Tabs>
    </div>
  );
}
