// Mock data models and demo data for AIVALA Web Dashboard

export interface TeamMember {
  id: string;
  name: string;
  role: string;
  status: 'active' | 'away' | 'offline';
  claimsProcessed: number;
  approvalRate: number;
  avgProcessingTime: string;
}

export interface FraudTrend {
  month: string;
  total: number;
  flagged: number;
  rejected: number;
}

export interface FraudPattern {
  type: string;
  count: number;
  percentage: number;
}

export interface MockClaim {
  id: string;
  customerName: string;
  customerId: string;
  type: 'motor' | 'property';
  policyNumber: string;
  incidentDate: string;
  submittedAt: string;
  location: string;
  estimatedCost: number;
  status: 'approved' | 'pending' | 'flagged' | 'rejected';
  description: string;
  fraudScore: number;
  vehicleNumber?: string;
  vehicleInfo?: string;
}

export interface Settlement {
  id: string;
  claimId: string;
  amount: number;
  method: 'bank_transfer' | 'upi' | 'direct_deposit';
  status: 'completed' | 'processing' | 'failed';
  transactionHash?: string;
}

// 4 team members aligned with TeamManagement statistics (Total 1,146 processed, avg 86.5%, active 3/4)
export const teamMembers: TeamMember[] = [
  {
    id: "tm-1",
    name: "Rajesh Sharma",
    role: "Senior Claims Adjuster",
    status: "active",
    claimsProcessed: 340,
    approvalRate: 88,
    avgProcessingTime: "12 min",
  },
  {
    id: "tm-2",
    name: "Priya Patel",
    role: "Forensics Specialist",
    status: "active",
    claimsProcessed: 312,
    approvalRate: 85,
    avgProcessingTime: "14 min",
  },
  {
    id: "tm-3",
    name: "Vikram Singh",
    role: "Claims Investigator",
    status: "active",
    claimsProcessed: 274,
    approvalRate: 89,
    avgProcessingTime: "13 min",
  },
  {
    id: "tm-4",
    name: "Ananya Iyer",
    role: "Junior Adjuster",
    status: "away",
    claimsProcessed: 220,
    approvalRate: 84,
    avgProcessingTime: "16 min",
  },
];

// Fraud trend data for the last 6 months
export const fraudTrends: FraudTrend[] = [
  { month: "Apr", total: 420, flagged: 45, rejected: 18 },
  { month: "May", total: 460, flagged: 52, rejected: 22 },
  { month: "Jun", total: 510, flagged: 48, rejected: 20 },
  { month: "Jul", total: 530, flagged: 61, rejected: 26 },
  { month: "Aug", total: 590, flagged: 58, rejected: 24 },
  { month: "Sep", total: 640, flagged: 72, rejected: 31 },
];

// Fraud type distribution and common patterns
export const fraudPatterns: FraudPattern[] = [
  { type: "Screen Re-recording", count: 48, percentage: 38 },
  { type: "Generative Tampering / Inpainting", count: 32, percentage: 25 },
  { type: "Duplicate / Re-submission", count: 24, percentage: 19 },
  { type: "EXIF / Metadata Tampering", count: 15, percentage: 12 },
  { type: "Visual Tampering Anomaly", count: 8, percentage: 6 },
];

// Demo claims for claims management and dashboard
export const mockClaims: MockClaim[] = [
  {
    id: "CLM-2024-001",
    customerName: "Rahul Verma",
    customerId: "CUST-9012",
    type: "motor",
    policyNumber: "POL-MH02-8821",
    incidentDate: "2024-09-10",
    submittedAt: "2024-09-10T14:30:00Z",
    location: "Mumbai, Maharashtra",
    estimatedCost: 45000,
    status: "approved",
    description: "Front bumper dent and left headlight housing crack.",
    fraudScore: 8,
    vehicleNumber: "MH-02-CB-4120",
    vehicleInfo: "Hyundai Creta (MH-02-CB-4120)",
  },
  {
    id: "CLM-2024-002",
    customerName: "Sneha Mukherjee",
    customerId: "CUST-4419",
    type: "motor",
    policyNumber: "POL-DL01-3312",
    incidentDate: "2024-09-11",
    submittedAt: "2024-09-11T10:15:00Z",
    location: "New Delhi, Delhi",
    estimatedCost: 120000,
    status: "flagged",
    description: "Extensive side panel dent with potential synthetic editing.",
    fraudScore: 78,
    vehicleNumber: "DL-01-AB-9831",
    vehicleInfo: "Honda City (DL-01-AB-9831)",
  },
  {
    id: "CLM-2024-003",
    customerName: "Amitabh Sen",
    customerId: "CUST-7721",
    type: "motor",
    policyNumber: "POL-KA03-1092",
    incidentDate: "2024-09-12",
    submittedAt: "2024-09-12T16:45:00Z",
    location: "Bengaluru, Karnataka",
    estimatedCost: 35000,
    status: "pending",
    description: "Rear fender collision damage during parking manoeuvre.",
    fraudScore: 14,
    vehicleNumber: "KA-03-MG-5511",
    vehicleInfo: "Tata Nexon (KA-03-MG-5511)",
  },
  {
    id: "CLM-2024-004",
    customerName: "Deepak Chawla",
    customerId: "CUST-3820",
    type: "motor",
    policyNumber: "POL-TN07-4401",
    incidentDate: "2024-09-13",
    submittedAt: "2024-09-13T11:20:00Z",
    location: "Chennai, Tamil Nadu",
    estimatedCost: 85000,
    status: "rejected",
    description: "Moiré pattern detected indicating monitor re-recording.",
    fraudScore: 92,
    vehicleNumber: "TN-07-JK-1188",
    vehicleInfo: "Maruti Swift (TN-07-JK-1188)",
  },
  {
    id: "CLM-2024-005",
    customerName: "Meera Nair",
    customerId: "CUST-6102",
    type: "motor",
    policyNumber: "POL-MH12-9904",
    incidentDate: "2024-09-14",
    submittedAt: "2024-09-14T09:05:00Z",
    location: "Pune, Maharashtra",
    estimatedCost: 28000,
    status: "approved",
    description: "Minor windshield stone chip and scratch.",
    fraudScore: 5,
    vehicleNumber: "MH-12-PQ-7723",
    vehicleInfo: "Kia Seltos (MH-12-PQ-7723)",
  },
];

// Demo settlement records
export const settlements: Settlement[] = [
  {
    id: "SET-1001",
    claimId: "CLM-2024-001",
    amount: 45000,
    method: "upi",
    status: "completed",
    transactionHash: "0x8f23c91d81ba24e90812efd",
  },
  {
    id: "SET-1002",
    claimId: "CLM-2024-005",
    amount: 28000,
    method: "bank_transfer",
    status: "completed",
    transactionHash: "0x3e11a77bc4012dc77918a0b",
  },
  {
    id: "SET-1003",
    claimId: "CLM-2024-003",
    amount: 35000,
    method: "direct_deposit",
    status: "processing",
  },
];
