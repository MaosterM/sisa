import { useMemo, useRef, useState } from 'react';
import { useNavigate } from '@tanstack/react-router';
import {
  AlertTriangle,
  CheckCircle2,
  FileSpreadsheet,
  PlugZap,
  ShieldCheck,
  Upload,
} from 'lucide-react';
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
import { generateSample90DayCsv } from '@/data/fixtures';
import { SisaApiHttpError } from '@/lib/api';
import {
  CSV_FIELD_LABELS,
  evaluateCsvDataQuality,
  normalizeCsvHeaders,
  parseCsvText,
  REQUIRED_CSV_FIELDS,
  suggestColumnMapping,
} from '@/lib/csv';
import {
  getNowMytIsoString,
  useIngestCsvMutation,
  useOnboardingState,
  useSaveOnboardingMutation,
  useSettingsState,
} from '@/lib/queries';
import { formatMyr, formatMytDateTime } from '@/lib/utils';
import type {
  CanonicalCsvField,
  DataQualityReport,
  OnboardingState,
  PosProvider,
  UserRole,
} from '@/types/domain';

const UNMAPPED_SENTINEL = '__unmapped__';

const POS_PROVIDERS: ReadonlyArray<{
  id: Exclude<PosProvider, 'csv'>;
  name: string;
  notes: string;
}> = [
  {
    id: 'storehub',
    name: 'StoreHub POS',
    notes: 'HMAC-SHA256 receipt webhooks · 15-min incremental sync',
  },
  {
    id: 'feedme',
    name: 'FeedMe POS',
    notes: 'Multi-outlet kitchen ticket & item modifier export',
  },
  {
    id: 'qashier',
    name: 'Qashier POS',
    notes: 'Cloud outlet SKU sales + shift close batch feed',
  },
  {
    id: 'loyverse',
    name: 'Loyverse POS',
    notes: 'REST receipt sync with Asia/Kuala_Lumpur offset',
  },
];

export function OnboardingPage() {
  const navigate = useNavigate();
  const { data: persisted } = useOnboardingState();
  const { data: settings } = useSettingsState();
  const saveMutation = useSaveOnboardingMutation();
  const ingestCsvMutation = useIngestCsvMutation();

  // Retain raw CSV file/text in memory for live POST /v1/ingest/csv on upload & column remapping
  const rawCsvRef = useRef<{ file: File | null; fileName: string; text: string } | null>(
    null,
  );
  const uploadSeqRef = useRef(0);
  const activeChainId =
    persisted.chainId ?? settings.outlets[0]?.chainId ?? 'chn_kopi_kawan';

  const [chainName, setChainName] = useState(
    typeof persisted.chainName === 'string'
      ? persisted.chainName
      : 'Kopi Kawan Malaysia Sdn Bhd',
  );
  const [signedInEmail, setSignedInEmail] = useState(
    typeof persisted.signedInEmail === 'string'
      ? persisted.signedInEmail
      : 'meiling@kopikawan.my',
  );
  const [signedInRole, setSignedInRole] = useState<UserRole>(persisted.signedInRole);
  const [signedInAtMyt, setSignedInAtMyt] = useState<string | null>(
    persisted.signedInAtMyt ?? null,
  );
  const [connectionMode, setConnectionMode] = useState<'csv' | 'pos'>(
    persisted.connectionMode,
  );
  const [posProvider, setPosProvider] = useState<PosProvider>(persisted.posProvider);
  const [posConnectedAtMyt, setPosConnectedAtMyt] = useState<string | null>(
    persisted.posConnectedAtMyt ?? null,
  );

  const [uploadedFileName, setUploadedFileName] = useState<string | null>(
    typeof persisted.uploadedFileName === 'string' ? persisted.uploadedFileName : null,
  );
  const [csvHeaders, setCsvHeaders] = useState<string[]>(() =>
    normalizeCsvHeaders(Array.isArray(persisted.csvHeaders) ? persisted.csvHeaders : []),
  );
  const [csvRows, setCsvRows] = useState<string[][]>(
    Array.isArray(persisted.csvPreviewRows) ? persisted.csvPreviewRows : [],
  );
  const [columnMapping, setColumnMapping] = useState<Record<string, string>>(
    persisted.columnMapping,
  );
  const [report, setReport] = useState<DataQualityReport | null>(
    persisted.dataQualityReport,
  );
  const [profileNotice, setProfileNotice] = useState<string | null>(null);
  const [ingestError, setIngestError] = useState<string | null>(null);

  const buildSnapshot = (
    overrides?: Partial<OnboardingState>,
  ): OnboardingState => {
    const safeEmail = typeof signedInEmail === 'string' ? signedInEmail.trim() : '';
    const safeChainName = typeof chainName === 'string' ? chainName.trim() : '';
    return {
      chainId: activeChainId,
      signedInRole,
      signedInEmail: safeEmail || 'ops@kopikawan.my',
      signedInAtMyt,
      chainName: safeChainName || 'Kopi Kawan Malaysia Sdn Bhd',
      connectionMode,
      posProvider,
      posWebhookUrl:
        persisted.posWebhookUrl ??
        `https://api.sisa.my/v1/ingest/pos-webhook/${activeChainId}`,
      posConnectedAtMyt,
      uploadedFileName,
      csvHeaders,
      csvPreviewRows: csvRows.slice(0, 5),
      columnMapping,
      dataQualityReport: report,
      completedAtMyt: persisted.completedAtMyt,
      ...overrides,
    };
  };

  const handleSaveProfile = () => {
    const nowMyt = getNowMytIsoString();
    const safeEmail = typeof signedInEmail === 'string' ? signedInEmail.trim() : '';
    setSignedInAtMyt(nowMyt);
    setProfileNotice(`Profile saved for ${safeEmail || 'operator'} (${signedInRole}).`);
    saveMutation.mutate(buildSnapshot({ signedInAtMyt: nowMyt }));
  };

  const syncCsvToApi = async (
    seq: number,
    fileName: string,
    rawText: string,
    mapping: Record<string, string>,
    fallbackReport: DataQualityReport,
    fileObj?: File | null,
    parsedHeaders?: string[],
    parsedRows?: string[][],
  ) => {
    try {
      const res = await ingestCsvMutation.mutateAsync({
        file: fileObj ?? null,
        fileName,
        rawText,
        columnMapping: mapping,
        posProvider: 'csv',
        fallbackReport,
      });
      if (seq !== uploadSeqRef.current || res.source !== 'api') {
        return;
      }
      setIngestError(null);
      setReport(res.report);
      setColumnMapping(res.report.columnMapping);
      saveMutation.mutate(
        buildSnapshot({
          connectionMode: 'csv',
          uploadedFileName: fileName,
          ...(parsedHeaders ? { csvHeaders: parsedHeaders } : {}),
          ...(parsedRows ? { csvPreviewRows: parsedRows.slice(0, 5) } : {}),
          columnMapping: res.report.columnMapping,
          dataQualityReport: res.report,
        }),
      );
    } catch (err) {
      if (seq !== uploadSeqRef.current) return;
      if (err instanceof SisaApiHttpError) {
        setIngestError(err.detail);
      } else {
        setIngestError(err instanceof Error ? err.message : 'CSV upload failed.');
      }
    }
  };

  const applyParsedCsv = (fileName: string, rawText: string, fileObj?: File | null) => {
    const seq = ++uploadSeqRef.current;
    rawCsvRef.current = { file: fileObj ?? null, fileName, text: rawText };
    setIngestError(null);

    const parsed = parseCsvText(rawText);
    const suggested =
      parsed.headers.length > 0
        ? suggestColumnMapping(parsed.headers)
        : { timestamp: '', outlet: '', sku: '', units_sold: '', price: '' };
    const evaluated = evaluateCsvDataQuality(
      parsed.headers,
      parsed.rows,
      suggested,
      settings.items,
      'csv',
    );

    setConnectionMode('csv');
    setUploadedFileName(fileName);
    setCsvHeaders(parsed.headers);
    setCsvRows(parsed.rows);
    setColumnMapping(suggested);
    setReport(evaluated);

    saveMutation.mutate(
      buildSnapshot({
        connectionMode: 'csv',
        uploadedFileName: fileName,
        csvHeaders: parsed.headers,
        csvPreviewRows: parsed.rows.slice(0, 5),
        columnMapping: suggested,
        dataQualityReport: evaluated,
      }),
    );

    void syncCsvToApi(
      seq,
      fileName,
      rawText,
      suggested,
      evaluated,
      fileObj ?? null,
      parsed.headers,
      parsed.rows,
    );
  };

  const handleFileUpload = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (!file) return;
    const text = await file.text();
    applyParsedCsv(file.name, text, file);
  };

  const handleLoadSampleCsv = () => {
    const sampleCsv = generateSample90DayCsv();
    applyParsedCsv('kopi_kawan_90day_pos_sample.csv', sampleCsv, null);
  };

  const handleColumnMapChange = (field: CanonicalCsvField, selectedValue: string) => {
    const mappedCol = selectedValue === UNMAPPED_SENTINEL ? '' : selectedValue;
    const nextMapping = {
      ...columnMapping,
      [field]: mappedCol,
    };
    setColumnMapping(nextMapping);

    if (csvHeaders.length > 0) {
      const evaluated = evaluateCsvDataQuality(
        csvHeaders,
        csvRows,
        nextMapping,
        settings.items,
        'csv',
      );
      setReport(evaluated);
      saveMutation.mutate(
        buildSnapshot({
          columnMapping: nextMapping,
          dataQualityReport: evaluated,
        }),
      );

      if (rawCsvRef.current) {
        const seq = ++uploadSeqRef.current;
        void syncCsvToApi(
          seq,
          rawCsvRef.current.fileName,
          rawCsvRef.current.text,
          nextMapping,
          evaluated,
          rawCsvRef.current.file,
        );
      }
    }
  };

  const handleConnectPos = () => {
    const nowMyt = getNowMytIsoString();
    const providerKey: PosProvider = posProvider === 'csv' ? 'storehub' : posProvider;
    const posReport: DataQualityReport = {
      totalRows: 10_800,
      validRows: 10_784,
      invalidRows: 0,
      duplicateRows: 16,
      dateSpanDays: 90,
      timezoneAssumed: 'Asia/Kuala_Lumpur',
      unmappedSkus: [],
      posProvider: providerKey,
      columnMapping: {
        timestamp: 'receipt_time_myt',
        outlet: 'outlet_code',
        sku: 'item_sku',
        units_sold: 'qty',
        price: 'unit_price_myr',
      },
      warnings: [
        '16 duplicate retry webhook events automatically deduplicated via idempotencyKey.',
      ],
      errors: [],
      mappedOutlets: settings.outlets.map((o) => o.code),
      minDateMyt: '2026-08-29',
      maxDateMyt: '2026-11-26',
      totalUnitsSold: 42_610,
      totalRevenueMyr: 184_320.5,
      isReadyToComplete: true,
    };

    setConnectionMode('pos');
    setPosProvider(providerKey);
    setPosConnectedAtMyt(nowMyt);
    setReport(posReport);

    saveMutation.mutate(
      buildSnapshot({
        connectionMode: 'pos',
        posProvider: providerKey,
        posConnectedAtMyt: nowMyt,
        dataQualityReport: posReport,
      }),
    );
  };

  const reportErrors = useMemo(
    () =>
      Array.isArray(report?.errors)
        ? report.errors.filter((err): err is string => typeof err === 'string')
        : [],
    [report],
  );
  const reportWarnings = useMemo(
    () =>
      Array.isArray(report?.warnings)
        ? report.warnings.filter((warn): warn is string => typeof warn === 'string')
        : [],
    [report],
  );
  const reportUnmappedSkus = useMemo(
    () =>
      Array.isArray(report?.unmappedSkus)
        ? report.unmappedSkus.filter((sku): sku is string => typeof sku === 'string')
        : [],
    [report],
  );

  const canComplete = useMemo(() => {
    if (!report) return false;
    if (typeof report.isReadyToComplete === 'boolean') {
      return report.isReadyToComplete;
    }
    return report.validRows > 0 && reportErrors.length === 0;
  }, [report, reportErrors.length]);

  const handleCompleteOnboarding = async () => {
    if (!canComplete) return;
    const nowMyt = getNowMytIsoString();
    await saveMutation.mutateAsync(
      buildSnapshot({
        completedAtMyt: nowMyt,
      }),
    );
    await navigate({ to: '/today' });
  };

  const previewRows = csvRows.slice(0, 3);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant="outline" className="font-tabular">
              Route 4 · /onboarding
            </Badge>
            {persisted.completedAtMyt ? (
              <Badge variant="default" className="font-tabular">
                Onboarding Complete · {formatMytDateTime(persisted.completedAtMyt)}
              </Badge>
            ) : (
              <Badge variant="warning" className="font-tabular">
                Setup In Progress
              </Badge>
            )}
          </div>
          <h1 className="mt-2 font-display text-2xl font-bold text-kopi sm:text-3xl">
            Sign-In &amp; POS / 90-Day CSV Onboarding
          </h1>
          <p className="mt-1 text-sm text-pass">
            Connect your Malaysian POS webhook or upload 90 days of historical sales CSV in{' '}
            <span className="font-tabular font-semibold text-kopi">Asia/Kuala_Lumpur (MYT)</span>{' '}
            and <span className="font-tabular font-semibold text-kopi">MYR</span>.
          </p>
        </div>

        <Button
          type="button"
          size="lg"
          disabled={!canComplete || saveMutation.isPending}
          onClick={handleCompleteOnboarding}
          data-testid="complete-onboarding-btn"
        >
          Complete Onboarding &amp; Open /today
        </Button>
      </div>

      {/* Step 1: Sign-in & Chain Context */}
      <Card>
        <CardHeader>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <CardTitle className="font-display text-xl">
                1. Operator Sign-In &amp; Chain Profile
              </CardTitle>
              <CardDescription>
                Authenticate your chain workspace and role before ingesting sales history.
              </CardDescription>
            </div>
            {signedInAtMyt && (
              <Badge variant="default" className="font-tabular">
                <ShieldCheck className="h-3.5 w-3.5" aria-hidden="true" />
                Signed in · {signedInRole}
              </Badge>
            )}
          </div>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="grid gap-4 md:grid-cols-3">
            <div className="space-y-1.5">
              <label
                htmlFor="onboarding-chain-name"
                className="text-xs font-semibold uppercase tracking-wide text-pass"
              >
                Chain Name
              </label>
              <Input
                id="onboarding-chain-name"
                value={chainName}
                onChange={(e) => setChainName(e.target.value)}
                placeholder="e.g. Kopi Kawan Malaysia Sdn Bhd"
              />
            </div>

            <div className="space-y-1.5">
              <label
                htmlFor="onboarding-email"
                className="text-xs font-semibold uppercase tracking-wide text-pass"
              >
                Operator Email
              </label>
              <Input
                id="onboarding-email"
                type="email"
                value={signedInEmail}
                onChange={(e) => setSignedInEmail(e.target.value)}
                placeholder="meiling@kopikawan.my"
              />
            </div>

            <div className="space-y-1.5">
              <span className="block text-xs font-semibold uppercase tracking-wide text-pass">
                Workspace Role
              </span>
              <Select
                value={signedInRole}
                onValueChange={(val) => setSignedInRole(val as UserRole)}
              >
                <SelectTrigger aria-label="Workspace Role">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="hq_ops">HQ Ops Manager</SelectItem>
                  <SelectItem value="supervisor">Outlet Supervisor</SelectItem>
                  <SelectItem value="ds_admin">Data Scientist / Admin</SelectItem>
                </SelectContent>
              </Select>
            </div>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-3">
            <Button type="button" variant="outline" onClick={handleSaveProfile}>
              Save Sign-In Profile
            </Button>
            {profileNotice && (
              <p className="text-xs font-medium text-pandan" role="status">
                {profileNotice}
              </p>
            )}
          </div>
        </CardContent>
      </Card>

      {/* Step 2: Data Ingestion Channel (CSV Upload vs POS Webhook) */}
      <Card>
        <CardHeader>
          <CardTitle className="font-display text-xl">
            2. Historical Sales Ingestion (90-Day CSV or POS Webhook)
          </CardTitle>
          <CardDescription>
            Sisa requires 90 days of hourly/daily SKU sales to calibrate seasonality, weekend
            patterns, and Malaysian holiday effects.
          </CardDescription>
        </CardHeader>
        <CardContent>
          <Tabs
            value={connectionMode}
            onValueChange={(val) => setConnectionMode(val as 'csv' | 'pos')}
          >
            <TabsList>
              <TabsTrigger value="csv">
                <FileSpreadsheet className="mr-2 h-4 w-4" aria-hidden="true" />
                90-Day POS CSV Upload
              </TabsTrigger>
              <TabsTrigger value="pos">
                <PlugZap className="mr-2 h-4 w-4" aria-hidden="true" />
                POS Webhook Connector
              </TabsTrigger>
            </TabsList>

            <TabsContent value="csv" className="space-y-5 pt-2">
              <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-dashed border-kopi/30 bg-marble p-4">
                <div className="space-y-1">
                  <p className="text-sm font-semibold text-kopi">
                    Upload POS Export CSV (UTF-8, comma-delimited)
                  </p>
                  <p className="text-xs text-pass">
                    {uploadedFileName
                      ? `Loaded file: ${uploadedFileName} (${csvRows.length} rows, ${csvHeaders.length} columns)`
                      : 'No CSV file loaded yet. Upload a file or load the 90-day Kopi Kawan sample dataset.'}
                  </p>
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  <label className="inline-flex min-h-11 cursor-pointer items-center gap-2 rounded-lg border border-kopi/25 bg-porcelain px-4 py-2 text-sm font-semibold text-kopi hover:bg-marble">
                    <Upload className="h-4 w-4" aria-hidden="true" />
                    <span>Choose CSV File</span>
                    <input
                      type="file"
                      accept=".csv,text/csv"
                      aria-label="Upload 90-day POS CSV"
                      onChange={handleFileUpload}
                      className="sr-only"
                    />
                  </label>

                  <Button
                    type="button"
                    variant="secondary"
                    onClick={handleLoadSampleCsv}
                  >
                    Load 90-Day Sample CSV
                  </Button>
                </div>
              </div>

              {csvHeaders.length > 0 && (
                <div className="space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <h3 className="text-sm font-semibold text-kopi">
                      Interactive Column Mapping
                    </h3>
                    <span className="font-tabular text-xs text-pass">
                      Map all 5 canonical Sisa fields to distinct CSV headers
                    </span>
                  </div>

                  <div className="grid gap-3 md:grid-cols-2 lg:grid-cols-3">
                    {REQUIRED_CSV_FIELDS.map((field) => {
                      const rawCol = columnMapping?.[field];
                      const currentCol = typeof rawCol === 'string' ? rawCol : '';
                      const meta = CSV_FIELD_LABELS[field];
                      return (
                        <div
                          key={field}
                          className="rounded-lg border border-kopi/15 bg-marble p-3"
                        >
                          <div className="mb-1.5 flex items-center justify-between gap-2">
                            <span className="text-xs font-semibold text-kopi">
                              {meta.label}
                            </span>
                            <Badge variant="outline" className="font-tabular text-[11px]">
                              {field}
                            </Badge>
                          </div>

                          <Select
                            value={currentCol || UNMAPPED_SENTINEL}
                            onValueChange={(val) => handleColumnMapChange(field, val)}
                          >
                            <SelectTrigger aria-label={`Map ${field} column`}>
                              <SelectValue placeholder="Select CSV column" />
                            </SelectTrigger>
                            <SelectContent>
                              <SelectItem value={UNMAPPED_SENTINEL}>
                                -- Unmapped --
                              </SelectItem>
                              {csvHeaders.map((header, idx) => (
                                <SelectItem key={`${idx}-${header}`} value={header}>
                                  {header}
                                </SelectItem>
                              ))}
                            </SelectContent>
                          </Select>

                          <p className="mt-1.5 text-[11px] text-pass">{meta.hint}</p>
                        </div>
                      );
                    })}
                  </div>
                </div>
              )}

              {previewRows.length > 0 && csvHeaders.length > 0 && (
                <div className="space-y-2">
                  <p className="text-xs font-semibold uppercase tracking-wide text-pass">
                    CSV Sample Preview (First {previewRows.length} Rows)
                  </p>
                  <div className="overflow-x-auto rounded-lg border border-kopi/15">
                    <table className="w-full border-collapse text-left text-xs">
                      <thead className="bg-marble text-pass">
                        <tr>
                          {csvHeaders.map((h, idx) => (
                            <th key={`${idx}-${h}`} className="border-b border-kopi/15 px-3 py-2 font-semibold">
                              {h}
                            </th>
                          ))}
                        </tr>
                      </thead>
                      <tbody>
                        {previewRows.map((row, rIdx) => (
                          <tr key={rIdx} className="border-b border-kopi/10 bg-porcelain">
                            {row.map((cell, cIdx) => (
                              <td key={cIdx} className="font-tabular px-3 py-1.5 text-kopi">
                                {cell || '—'}
                              </td>
                            ))}
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}
            </TabsContent>

            <TabsContent value="pos" className="space-y-4 pt-2">
              <div className="grid gap-4 md:grid-cols-2">
                <div className="space-y-1.5">
                  <span className="block text-xs font-semibold uppercase tracking-wide text-pass">
                    Malaysian POS Provider
                  </span>
                  <Select
                    value={posProvider === 'csv' ? 'storehub' : posProvider}
                    onValueChange={(val) => setPosProvider(val as PosProvider)}
                  >
                    <SelectTrigger aria-label="Malaysian POS Provider">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      {POS_PROVIDERS.map((p) => (
                        <SelectItem key={p.id} value={p.id}>
                          {p.name}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                  <p className="text-xs text-pass">
                    {
                      POS_PROVIDERS.find(
                        (p) => p.id === (posProvider === 'csv' ? 'storehub' : posProvider),
                      )?.notes
                    }
                  </p>
                </div>

                <div className="space-y-1.5">
                  <span className="block text-xs font-semibold uppercase tracking-wide text-pass">
                    Idempotent Webhook Endpoint (MYT)
                  </span>
                  <div className="font-tabular rounded-lg border border-kopi/20 bg-marble px-3 py-2.5 text-xs text-kopi break-all">
                    {persisted.posWebhookUrl ??
                      'https://api.sisa.my/v1/ingest/pos-webhook/chn_kopi_kawan'}
                  </div>
                  <p className="text-xs text-pass">
                    Retries deduplicated by <span className="font-tabular">idempotencyKey</span>.
                  </p>
                </div>
              </div>

              <div className="flex flex-wrap items-center gap-3">
                <Button type="button" onClick={handleConnectPos}>
                  Connect POS &amp; Verify Readiness
                </Button>
                {posConnectedAtMyt && (
                  <Badge variant="default" className="font-tabular">
                    Connected · {formatMytDateTime(posConnectedAtMyt)}
                  </Badge>
                )}
              </div>
            </TabsContent>
          </Tabs>
        </CardContent>
      </Card>

      {/* Step 3: Quantitative Data Quality Report */}
      <Card>
        <CardHeader>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <CardTitle className="font-display text-xl">
                3. Data-Quality &amp; Readiness Report
              </CardTitle>
              <CardDescription>
                Validates MYT timestamps, MYR pricing, duplicate receipt protection, and SKU
                linkage before generating your prep list.
              </CardDescription>
            </div>
            {report && (
              <Badge
                variant={canComplete ? 'default' : 'destructive'}
                className="font-tabular"
              >
                {canComplete ? 'Ready for /today' : 'Action Required'}
              </Badge>
            )}
          </div>
        </CardHeader>
        <CardContent className="space-y-4">
          {ingestError && (
            <Alert variant="destructive" role="alert" data-testid="ingest-error-alert">
              <AlertTriangle className="h-4 w-4" aria-hidden="true" />
              <AlertTitle>CSV Ingestion Rejected</AlertTitle>
              <AlertDescription>{ingestError}</AlertDescription>
            </Alert>
          )}
          {!report ? (
            <p className="text-sm text-pass">
              Upload a POS CSV, click <strong>Load 90-Day Sample CSV</strong>, or connect a POS
              provider above to generate your Data-Quality Report.
            </p>
          ) : (
            <>
              {reportErrors.length > 0 && (
                <Alert variant="destructive" role="alert">
                  <AlertTriangle className="h-4 w-4" aria-hidden="true" />
                  <AlertTitle>Blocking Validation Errors</AlertTitle>
                  <AlertDescription>
                    <ul className="list-disc pl-4">
                      {reportErrors.map((err) => (
                        <li key={err}>{err}</li>
                      ))}
                    </ul>
                  </AlertDescription>
                </Alert>
              )}

              {reportWarnings.length > 0 && (
                <Alert variant="warning" role="status">
                  <AlertTriangle className="h-4 w-4" aria-hidden="true" />
                  <AlertTitle>Data-Quality Notices</AlertTitle>
                  <AlertDescription>
                    <ul className="list-disc pl-4">
                      {reportWarnings.map((warn) => (
                        <li key={warn}>{warn}</li>
                      ))}
                    </ul>
                  </AlertDescription>
                </Alert>
              )}

              <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
                <div className="rounded-lg border border-kopi/15 bg-marble p-3">
                  <p className="text-xs font-semibold uppercase text-pass">Valid / Total Rows</p>
                  <p className="font-tabular mt-1 text-xl font-bold text-kopi">
                    {report.validRows.toLocaleString()} / {report.totalRows.toLocaleString()}
                  </p>
                  <p className="font-tabular text-xs text-pass">
                    Invalid: {report.invalidRows} · Duplicates: {report.duplicateRows}
                  </p>
                </div>

                <div className="rounded-lg border border-kopi/15 bg-marble p-3">
                  <p className="text-xs font-semibold uppercase text-pass">Date Span</p>
                  <p className="font-tabular mt-1 text-xl font-bold text-kopi">
                    {report.dateSpanDays} / 90 days
                  </p>
                  <p className="font-tabular text-xs text-pass">
                    {report.minDateMyt ?? '—'} → {report.maxDateMyt ?? '—'}
                  </p>
                </div>

                <div className="rounded-lg border border-kopi/15 bg-marble p-3">
                  <p className="text-xs font-semibold uppercase text-pass">Timezone &amp; Currency</p>
                  <p className="font-tabular mt-1 text-base font-bold text-kopi">
                    {report.timezoneAssumed === 'Asia/Kuala_Lumpur'
                      ? 'Asia/Kuala_Lumpur'
                      : 'Assumed MYT (+08:00)'}
                  </p>
                  <p className="font-tabular text-xs text-pass">
                    Currency: MYR (RM){' '}
                    {typeof report.totalRevenueMyr === 'number'
                      ? `· ${formatMyr(report.totalRevenueMyr)}`
                      : ''}
                  </p>
                </div>

                <div className="rounded-lg border border-kopi/15 bg-marble p-3">
                  <p className="text-xs font-semibold uppercase text-pass">Unmapped SKUs</p>
                  <p className="font-tabular mt-1 text-xl font-bold text-kopi">
                    {reportUnmappedSkus.length}
                  </p>
                  <p className="text-xs text-pass">
                    {reportUnmappedSkus.length === 0
                      ? 'All SKUs matched to Menu Settings'
                      : reportUnmappedSkus.slice(0, 3).join(', ')}
                  </p>
                </div>
              </div>

              <div className="flex flex-wrap items-center justify-between gap-3 border-t border-kopi/15 pt-4">
                <div className="flex items-center gap-2 text-sm text-pass">
                  <CheckCircle2
                    className={canComplete ? 'h-4 w-4 text-pandan' : 'h-4 w-4 text-pass'}
                    aria-hidden="true"
                  />
                  <span>
                    {canComplete
                      ? 'Validation passed. Proceed to your tablet prep list.'
                      : 'Resolve blocking errors above to continue.'}
                  </span>
                </div>

                <Button
                  type="button"
                  size="lg"
                  disabled={!canComplete || saveMutation.isPending}
                  onClick={handleCompleteOnboarding}
                >
                  Complete Onboarding &amp; Open /today
                </Button>
              </div>
            </>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
