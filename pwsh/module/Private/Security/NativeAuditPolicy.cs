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

        [DllImport("advapi32.dll")]
        private static extern void AuditFree(IntPtr buffer);

        public static uint ReadProcessCreationFlags()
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

                return result.AuditingInformation;
            }
            finally
            {
                AuditFree(buffer);
            }
        }
    }
}
