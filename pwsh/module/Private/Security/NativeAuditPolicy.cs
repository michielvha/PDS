using System;
using System.ComponentModel;
using System.Runtime.InteropServices;

namespace Pds.Security
{
    public static class NativeAuditPolicy
    {
        [StructLayout(LayoutKind.Sequential)]
        private struct AuditPolicyInformation
        {
            public Guid AuditSubCategoryGuid;
            public uint AuditingInformation;
            public Guid AuditCategoryGuid;
        }

        [DllImport("advapi32.dll", SetLastError = true)]
        [return: MarshalAs(UnmanagedType.U1)]
        private static extern bool AuditQuerySystemPolicy(ref Guid subCategory, uint count, out IntPtr policy);

        [DllImport("advapi32.dll", SetLastError = true)]
        [return: MarshalAs(UnmanagedType.U1)]
        private static extern bool AuditSetSystemPolicy(ref AuditPolicyInformation policy, uint count);

        [DllImport("advapi32.dll")]
        private static extern void AuditFree(IntPtr buffer);

        private static AuditPolicyInformation ReadProcessCreationPolicy()
        {
            Guid subCategory = new Guid("0cce922b-69ae-11d9-bed3-505054503030");
            IntPtr buffer;
            if (!AuditQuerySystemPolicy(ref subCategory, 1, out buffer))
                throw new Win32Exception(Marshal.GetLastWin32Error());

            if (buffer == IntPtr.Zero)
                throw new InvalidOperationException("The audit policy query returned no result.");

            try
            {
                AuditPolicyInformation result = (AuditPolicyInformation)Marshal.PtrToStructure(buffer, typeof(AuditPolicyInformation));
                if (result.AuditSubCategoryGuid != subCategory)
                    throw new InvalidOperationException("The audit policy result did not match Process Creation.");

                return result;
            }
            finally
            {
                AuditFree(buffer);
            }
        }

        public static uint ReadProcessCreationFlags()
        {
            return ReadProcessCreationPolicy().AuditingInformation;
        }

        private static uint SuccessFlags(uint original)
        {
            // Zero means unchanged to AuditSetSystemPolicy; this API cannot
            // restore a prior zero value as an exact independently read state.
            if (original < 1 || original > 4)
                throw new InvalidOperationException("The original audit options cannot be exactly restored.");
            return original == 4 ? 1u : original | 1u;
        }

        private static void ChangeProcessCreationFlags(uint expected, uint target)
        {
            AuditPolicyInformation policy = ReadProcessCreationPolicy();
            if (policy.AuditingInformation != expected)
                throw new InvalidOperationException("The process creation audit options changed.");
            if (expected == target)
                return;
            policy.AuditingInformation = target;
            if (!AuditSetSystemPolicy(ref policy, 1))
                throw new Win32Exception(Marshal.GetLastWin32Error());
            if (ReadProcessCreationFlags() != target)
                throw new InvalidOperationException("The native process creation audit options did not verify.");
        }

        public static void EnableProcessCreationSuccess(uint original)
        {
            ChangeProcessCreationFlags(original, SuccessFlags(original));
        }

        public static void RestoreProcessCreationSuccess(uint applied, uint original)
        {
            if (applied != SuccessFlags(original))
                throw new InvalidOperationException("The recorded applied state is not the selected process creation hardening action.");
            ChangeProcessCreationFlags(applied, original);
        }
    }
}
