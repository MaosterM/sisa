import { useEffect, useRef, useState } from 'react';
import { Link } from '@tanstack/react-router';
import { AlertTriangle, Pencil, UserPlus, Users } from 'lucide-react';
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
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { Switch } from '@/components/ui/switch';
import { SisaApiHttpError } from '@/lib/api';
import { useAuthSession } from '@/lib/auth';
import {
  useCreateUserMutation,
  usePatchUserMutation,
  useSettingsState,
  useUsersList,
} from '@/lib/queries';
import type { AdminUser, UserRole } from '@/types/domain';

// --- Section 1: Role Labels & Outlet Scope Helpers ---

const ROLE_LABELS: Record<UserRole, string> = {
  supervisor: 'Outlet Supervisor',
  hq_ops: 'HQ Ops Manager',
  ds_admin: 'DS Admin',
};

function toggleOutletInList(list: string[], outletId: string): string[] {
  return list.includes(outletId)
    ? list.filter((id) => id !== outletId)
    : [...list, outletId];
}

// --- Section 2: DS Admin User Directory Page (/users) ---

/**
 * PDPA-compliant staff user administration (/users, ds_admin only).
 * Unmasked fullName and email are fetched strictly from /v1/users* for the caller's chainId.
 */
export function UsersPage() {
  const { session } = useAuthSession();
  const isDsAdmin = session?.role === 'ds_admin';
  const { data: usersResp, isLoading, error: listError } = useUsersList(isDsAdmin);
  const { data: settings } = useSettingsState();
  const createUserMutation = useCreateUserMutation();
  const patchUserMutation = usePatchUserMutation();

  const users = usersResp?.items ?? [];
  const chainOutlets = session?.chainId
    ? settings.outlets.filter((o) => o.chainId === session.chainId)
    : settings.outlets;
  const chainOutletIdsKey = chainOutlets.map((o) => o.outletId).join(',');
  const hasToggledOutletsRef = useRef(false);

  // Create-user form state
  const [newFullName, setNewFullName] = useState('');
  const [newEmail, setNewEmail] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [newRole, setNewRole] = useState<UserRole>('supervisor');
  const [newOutletIds, setNewOutletIds] = useState<string[]>(() =>
    chainOutlets[0]?.outletId ? [chainOutlets[0].outletId] : [],
  );

  // Reconcile default outlet selection when chain outlets load so non-default chains never retain stale fixture IDs
  useEffect(() => {
    const validIds = new Set(chainOutlets.map((o) => o.outletId));
    setNewOutletIds((prev) => {
      const filtered = prev.filter((id) => validIds.has(id));
      const hadStale = filtered.length !== prev.length;
      if (filtered.length > 0 && !hadStale) {
        return prev;
      }
      if (filtered.length > 0) {
        return filtered;
      }
      if (hadStale || !hasToggledOutletsRef.current) {
        return chainOutlets[0]?.outletId ? [chainOutlets[0].outletId] : [];
      }
      return filtered;
    });
  }, [chainOutletIdsKey]);
  const [newIsActive, setNewIsActive] = useState(true);
  const [formNotice, setFormNotice] = useState<string | null>(null);
  const [formError, setFormError] = useState<string | null>(null);

  // Edit-user dialog state
  const [editingUser, setEditingUser] = useState<AdminUser | null>(null);
  const [editFullName, setEditFullName] = useState('');
  const [editRole, setEditRole] = useState<UserRole>('supervisor');
  const [editOutletIds, setEditOutletIds] = useState<string[]>([]);
  const [editIsActive, setEditIsActive] = useState(true);
  const [editPassword, setEditPassword] = useState('');
  const [editError, setEditError] = useState<string | null>(null);

  const openEditDialog = (user: AdminUser) => {
    setEditingUser(user);
    setEditFullName(user.fullName);
    setEditRole(user.role);
    setEditOutletIds(Array.isArray(user.outletIds) ? [...user.outletIds] : []);
    setEditIsActive(user.isActive);
    setEditPassword('');
    setEditError(null);
  };

  const handleCreateUser = async (event: React.FormEvent) => {
    event.preventDefault();
    setFormNotice(null);
    setFormError(null);
    try {
      const validOutletIds = new Set(chainOutlets.map((o) => o.outletId));
      const scopedSupervisorOutlets = newOutletIds.filter((id) => validOutletIds.has(id));
      const created = await createUserMutation.mutateAsync({
        fullName: newFullName.trim(),
        email: newEmail.trim(),
        password: newPassword,
        role: newRole,
        outletIds:
          newRole === 'supervisor'
            ? scopedSupervisorOutlets
            : chainOutlets.map((o) => o.outletId),
        isActive: newIsActive,
      });
      setNewFullName('');
      setNewEmail('');
      setNewPassword('');
      setFormNotice(
        `Created user ${created.displayInitials} (${created.role}) for chain ${created.chainId}.`,
      );
    } catch (err) {
      if (err instanceof SisaApiHttpError) {
        setFormError(err.detail);
      } else {
        setFormError(err instanceof Error ? err.message : 'Failed to create user.');
      }
    }
  };

  const handleSaveEdit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!editingUser) return;
    setEditError(null);
    try {
      const validOutletIds = new Set(chainOutlets.map((o) => o.outletId));
      const updated = await patchUserMutation.mutateAsync({
        userId: editingUser.userId,
        body: {
          fullName: editFullName.trim(),
          role: editRole,
          outletIds:
            editRole === 'supervisor'
              ? editOutletIds.filter((id) => validOutletIds.has(id))
              : chainOutlets.map((o) => o.outletId),
          isActive: editIsActive,
          ...(editPassword.trim() ? { password: editPassword } : {}),
        },
      });
      setFormNotice(`Updated ${updated.displayInitials} (${updated.role}).`);
      setEditingUser(null);
    } catch (err) {
      if (err instanceof SisaApiHttpError) {
        setEditError(err.detail);
      } else {
        setEditError(err instanceof Error ? err.message : 'Failed to update user.');
      }
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant="outline" className="font-tabular">
              Admin · /users
            </Badge>
            <Badge variant="default" className="font-tabular">
              PDPA Restricted · ds_admin Only
            </Badge>
          </div>
          <h1 className="mt-2 font-display text-2xl font-bold text-kopi sm:text-3xl">
            Chain User Directory &amp; Role Access
          </h1>
          <p className="mt-1 text-sm text-pass">
            Manage staff credentials, canonical RBAC roles, and supervisor outlet assignments
            for <span className="font-tabular font-semibold text-kopi">{session?.chainId}</span>.
          </p>
        </div>

        <Button asChild variant="outline" className="min-h-11">
          <Link to="/settings">Back to /settings</Link>
        </Button>
      </div>

      {formNotice && (
        <div
          role="status"
          data-testid="users-notice-banner"
          className="rounded-xl border border-pandan/40 bg-pandan/10 px-4 py-3 text-sm font-semibold text-pandan"
        >
          {formNotice}
        </div>
      )}

      {listError && (
        <Alert variant="destructive" role="alert">
          <AlertTriangle className="h-4 w-4" aria-hidden="true" />
          <AlertTitle>Unable to Load User Directory</AlertTitle>
          <AlertDescription>
            {listError instanceof Error ? listError.message : 'Failed to fetch /v1/users.'}
          </AlertDescription>
        </Alert>
      )}

      {/* Create Staff User Card */}
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 font-display text-xl">
            <UserPlus className="h-5 w-5 text-pandan" aria-hidden="true" />
            <span>Add Staff Account</span>
          </CardTitle>
          <CardDescription>
            Raw staff names and emails remain confined to the chain&apos;s{' '}
            <span className="font-tabular">users</span> collection and are never exposed on
            operational kitchen routes.
          </CardDescription>
        </CardHeader>
        <CardContent>
          <form onSubmit={handleCreateUser} className="space-y-4">
            {formError && (
              <Alert variant="destructive" role="alert" data-testid="create-user-error">
                <AlertTriangle className="h-4 w-4" aria-hidden="true" />
                <AlertTitle>User Creation Rejected</AlertTitle>
                <AlertDescription>{formError}</AlertDescription>
              </Alert>
            )}

            <div className="grid gap-3 md:grid-cols-4">
              <div className="space-y-1">
                <label
                  htmlFor="new-user-fullname"
                  className="text-xs font-semibold uppercase tracking-wide text-pass"
                >
                  Full Name
                </label>
                <Input
                  id="new-user-fullname"
                  required
                  value={newFullName}
                  onChange={(e) => setNewFullName(e.target.value)}
                  placeholder="e.g. Nurul Huda"
                  className="min-h-11"
                  data-testid="new-user-fullname"
                />
              </div>

              <div className="space-y-1">
                <label
                  htmlFor="new-user-email"
                  className="text-xs font-semibold uppercase tracking-wide text-pass"
                >
                  Work Email
                </label>
                <Input
                  id="new-user-email"
                  type="email"
                  required
                  value={newEmail}
                  onChange={(e) => setNewEmail(e.target.value)}
                  placeholder="nurul@chain.my"
                  className="min-h-11"
                  data-testid="new-user-email"
                />
              </div>

              <div className="space-y-1">
                <label
                  htmlFor="new-user-password"
                  className="text-xs font-semibold uppercase tracking-wide text-pass"
                >
                  Initial Password
                </label>
                <Input
                  id="new-user-password"
                  type="password"
                  required
                  minLength={8}
                  value={newPassword}
                  onChange={(e) => setNewPassword(e.target.value)}
                  placeholder="Minimum 8 chars"
                  className="min-h-11"
                  data-testid="new-user-password"
                />
              </div>

              <div className="space-y-1">
                <span className="block text-xs font-semibold uppercase tracking-wide text-pass">
                  Canonical Role
                </span>
                <Select
                  value={newRole}
                  onValueChange={(val) => setNewRole(val as UserRole)}
                >
                  <SelectTrigger aria-label="New User Role" className="min-h-11">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="supervisor">Outlet Supervisor</SelectItem>
                    <SelectItem value="hq_ops">HQ Ops Manager</SelectItem>
                    <SelectItem value="ds_admin">DS Admin</SelectItem>
                  </SelectContent>
                </Select>
              </div>
            </div>

            {newRole === 'supervisor' && chainOutlets.length > 0 && (
              <div className="space-y-2 rounded-lg border border-kopi/15 bg-marble p-3">
                <p className="text-xs font-semibold uppercase tracking-wide text-pass">
                  Assigned Supervisor Outlets
                </p>
                <div className="flex flex-wrap gap-2">
                  {chainOutlets.map((o) => {
                    const checked = newOutletIds.includes(o.outletId);
                    return (
                      <label
                        key={o.outletId}
                        className="inline-flex min-h-11 cursor-pointer items-center gap-2 rounded-lg border border-kopi/20 bg-porcelain px-3 py-1.5 text-xs font-medium text-kopi"
                      >
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={() => {
                            hasToggledOutletsRef.current = true;
                            setNewOutletIds((prev) => toggleOutletInList(prev, o.outletId));
                          }}
                        />
                        <span>
                          {o.name} ({o.code})
                        </span>
                      </label>
                    );
                  })}
                </div>
              </div>
            )}

            <div className="flex flex-wrap items-center justify-between gap-3">
              <label className="inline-flex min-h-11 cursor-pointer items-center gap-2 text-xs font-semibold text-kopi">
                <Switch checked={newIsActive} onCheckedChange={setNewIsActive} />
                <span>Account Active</span>
              </label>

              <Button
                type="submit"
                disabled={createUserMutation.isPending}
                className="min-h-11"
                data-testid="create-user-submit-btn"
              >
                <UserPlus className="h-4 w-4" aria-hidden="true" />
                <span>{createUserMutation.isPending ? 'Creating...' : 'Create User'}</span>
              </Button>
            </div>
          </form>
        </CardContent>
      </Card>

      {/* Chain User Directory Table */}
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 font-display text-xl">
            <Users className="h-5 w-5 text-pandan" aria-hidden="true" />
            <span>Chain Accounts ({users.length})</span>
          </CardTitle>
        </CardHeader>
        <CardContent>
          {isLoading ? (
            <p className="text-sm text-pass">Loading chain user directory...</p>
          ) : (
            <div className="overflow-x-auto rounded-xl border border-kopi/15">
              <table className="w-full min-w-[760px] border-collapse text-left text-sm">
                <thead className="bg-marble text-xs uppercase tracking-wide text-pass">
                  <tr className="border-b border-kopi/15">
                    <th className="px-3 py-3 font-semibold">Staff Member</th>
                    <th className="px-3 py-3 font-semibold">Initials</th>
                    <th className="px-3 py-3 font-semibold">Role</th>
                    <th className="px-3 py-3 font-semibold">Assigned Outlets</th>
                    <th className="px-3 py-3 font-semibold">Status</th>
                    <th className="px-3 py-3 font-semibold">Action</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-kopi/10 bg-porcelain">
                  {users.length === 0 ? (
                    <tr>
                      <td colSpan={6} className="px-3 py-6 text-center text-sm text-pass">
                        No user accounts returned for {session?.chainId}.
                      </td>
                    </tr>
                  ) : (
                    users.map((user) => (
                      <tr key={user.userId} data-testid={`user-row-${user.userId}`}>
                        <td className="px-3 py-3">
                          <div className="font-semibold text-kopi">{user.fullName}</div>
                          <div className="font-tabular text-xs text-pass">
                            {user.email} · {user.userId}
                          </div>
                        </td>
                        <td className="px-3 py-3">
                          <Badge variant="outline" className="font-tabular">
                            {user.displayInitials}
                          </Badge>
                        </td>
                        <td className="px-3 py-3">
                          <Badge variant="secondary" className="font-tabular">
                            {ROLE_LABELS[user.role] ?? user.role}
                          </Badge>
                        </td>
                        <td className="font-tabular px-3 py-3 text-xs text-pass">
                          {user.role === 'supervisor'
                            ? user.outletIds.join(', ') || 'None'
                            : `All chain outlets (${user.outletIds.length || chainOutlets.length})`}
                        </td>
                        <td className="px-3 py-3">
                          <Badge variant={user.isActive ? 'default' : 'destructive'}>
                            {user.isActive ? 'Active' : 'Disabled'}
                          </Badge>
                        </td>
                        <td className="px-3 py-3">
                          <Button
                            type="button"
                            size="sm"
                            variant="outline"
                            className="min-h-11"
                            data-testid={`edit-user-btn-${user.userId}`}
                            onClick={() => openEditDialog(user)}
                          >
                            <Pencil className="h-3.5 w-3.5" aria-hidden="true" />
                            <span>Edit</span>
                          </Button>
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          )}
        </CardContent>
      </Card>

      {/* Edit User Dialog */}
      <Dialog
        open={editingUser !== null}
        onOpenChange={(open) => {
          if (!open) setEditingUser(null);
        }}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Edit User ({editingUser?.userId})</DialogTitle>
            <DialogDescription>
              Update role, outlet scope, active status, or rotate password for{' '}
              <span className="font-tabular">{editingUser?.email}</span>.
            </DialogDescription>
          </DialogHeader>

          <form onSubmit={handleSaveEdit} className="mt-4 space-y-4">
            {editError && (
              <Alert variant="destructive" role="alert">
                <AlertTriangle className="h-4 w-4" aria-hidden="true" />
                <AlertTitle>Update Failed</AlertTitle>
                <AlertDescription>{editError}</AlertDescription>
              </Alert>
            )}

            <div className="space-y-1">
              <label
                htmlFor="edit-user-fullname"
                className="text-xs font-semibold uppercase tracking-wide text-pass"
              >
                Full Name
              </label>
              <Input
                id="edit-user-fullname"
                required
                value={editFullName}
                onChange={(e) => setEditFullName(e.target.value)}
                className="min-h-11"
                data-testid="edit-user-fullname"
              />
            </div>

            <div className="space-y-1">
              <span className="block text-xs font-semibold uppercase tracking-wide text-pass">
                Canonical Role
              </span>
              <Select
                value={editRole}
                onValueChange={(val) => setEditRole(val as UserRole)}
              >
                <SelectTrigger aria-label="Edit User Role" className="min-h-11">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="supervisor">Outlet Supervisor</SelectItem>
                  <SelectItem value="hq_ops">HQ Ops Manager</SelectItem>
                  <SelectItem value="ds_admin">DS Admin</SelectItem>
                </SelectContent>
              </Select>
            </div>

            {editRole === 'supervisor' && chainOutlets.length > 0 && (
              <div className="space-y-2 rounded-lg border border-kopi/15 bg-marble p-3">
                <p className="text-xs font-semibold uppercase tracking-wide text-pass">
                  Assigned Supervisor Outlets
                </p>
                <div className="flex flex-wrap gap-2">
                  {chainOutlets.map((o) => (
                    <label
                      key={o.outletId}
                      className="inline-flex min-h-11 cursor-pointer items-center gap-2 rounded-lg border border-kopi/20 bg-porcelain px-3 py-1.5 text-xs font-medium text-kopi"
                    >
                      <input
                        type="checkbox"
                        checked={editOutletIds.includes(o.outletId)}
                        onChange={() =>
                          setEditOutletIds((prev) => toggleOutletInList(prev, o.outletId))
                        }
                      />
                      <span>{o.name}</span>
                    </label>
                  ))}
                </div>
              </div>
            )}

            <div className="space-y-1">
              <label
                htmlFor="edit-user-password"
                className="text-xs font-semibold uppercase tracking-wide text-pass"
              >
                Reset Password (Optional)
              </label>
              <Input
                id="edit-user-password"
                type="password"
                minLength={8}
                value={editPassword}
                onChange={(e) => setEditPassword(e.target.value)}
                placeholder="Leave blank to keep existing password"
                className="min-h-11"
              />
            </div>

            <div className="flex flex-wrap items-center justify-between gap-3 pt-2">
              <label className="inline-flex min-h-11 cursor-pointer items-center gap-2 text-xs font-semibold text-kopi">
                <Switch checked={editIsActive} onCheckedChange={setEditIsActive} />
                <span>Account Active</span>
              </label>

              <div className="flex items-center gap-2">
                <Button
                  type="button"
                  variant="outline"
                  className="min-h-11"
                  onClick={() => setEditingUser(null)}
                >
                  Cancel
                </Button>
                <Button
                  type="submit"
                  disabled={patchUserMutation.isPending}
                  className="min-h-11"
                  data-testid="save-user-edit-btn"
                >
                  {patchUserMutation.isPending ? 'Saving...' : 'Save Changes'}
                </Button>
              </div>
            </div>
          </form>
        </DialogContent>
      </Dialog>
    </div>
  );
}
