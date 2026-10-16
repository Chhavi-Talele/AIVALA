"""
Synthetic vehicle registration dataset for AIVALA Layer 5 validation.
Maps Indian car number plates to the registered policyholder name.
"""

# plate (normalised – no spaces, uppercase) → registered owner name
POLICYHOLDER_DB: dict[str, str] = {
    # Maharashtra
    "MH12AB1234": "Rahul Sharma",
    "MH01CD5678": "Priya Mehta",
    "MH14EF9012": "Suresh Patil",
    "MH04GH3456": "Anjali Joshi",
    "MH20IJ7890": "Vikram Desai",

    # Delhi
    "DL8CAB2345": "Amit Gupta",
    "DL3CDF6789": "Neha Kapoor",
    "DL10EG1234": "Rohit Verma",
    "DL7CFH5678": "Sunita Agarwal",
    "DL4CGI9012": "Manish Tiwari",

    # Karnataka
    "KA01MN3456": "Deepa Nair",
    "KA03PQ7890": "Kiran Kumar",
    "KA05RS2345": "Lakshmi Rao",
    "KA19TU6789": "Naveen Gowda",
    "KA41VW1234": "Shweta Hegde",

    # Tamil Nadu
    "TN01XY5678": "Ramesh Krishnan",
    "TN22ZA9012": "Kavitha Subramaniam",
    "TN38BC3456": "Murugan Pillai",
    "TN09DE7890": "Saranya Venkatesh",
    "TN45FG2345": "Arun Chandrasekaran",

    # Gujarat
    "GJ01HI6789": "Hardik Patel",
    "GJ05JK1234": "Ritu Shah",
    "GJ18LM5678": "Chirag Trivedi",
    "GJ09NO9012": "Bhavna Modi",
    "GJ27PQ3456": "Jignesh Parmar",

    # Uttar Pradesh
    "UP32RS7890": "Sandeep Yadav",
    "UP80TU2345": "Pooja Mishra",
    "UP65VW6789": "Dinesh Kumar",
    "UP14XY1234": "Meena Srivastava",
    "UP53ZA5678": "Rakesh Singh",

    # Rajasthan
    "RJ14BC9012": "Geeta Sharma",
    "RJ01DE3456": "Ajay Mathur",
    "RJ27FG7890": "Kamla Choudhary",

    # Telangana
    "TS09HI2345": "Srinivas Reddy",
    "TS07JK6789": "Padma Rao",
    "TS11LM1234": "Venkat Naidu",

    # West Bengal
    "WB02NO5678": "Subhash Chatterjee",
    "WB01PQ9012": "Mitali Banerjee",

    # Punjab
    "PB10RS3456": "Gurpreet Singh",
    "PB65TU7890": "Harpreet Kaur",

    # Haryana
    "HR26VW2345": "Rajesh Duhan",
    "HR55XY6789": "Seema Hooda",

    # Madhya Pradesh
    "MP09ZA1234": "Abhishek Chouhan",
    "MP04BC5678": "Kavita Dubey",

    # Andhra Pradesh
    "AP28DE9012": "Raju Varma",
    "AP16FG3456": "Sirisha Murthy",

    # Odisha
    "OD02HI7890": "Bijay Mohanty",
    "OD05JK2345": "Sasmita Panda",
}


def normalise_plate(raw: str) -> str:
    """Strip spaces/hyphens and uppercase for consistent lookup."""
    return raw.replace(" ", "").replace("-", "").upper().strip()


def validate_registration(plate: str, submitted_name: str) -> dict:
    """Return pass/fail for a plate → name check."""
    norm = normalise_plate(plate)
    owner = POLICYHOLDER_DB.get(norm)

    if owner is None:
        return {
            "passed": False,
            "error_code": "REGISTRATION_NOT_FOUND",
            "message": f"Plate {norm!r} not found in the policy database.",
            "plate_normalised": norm,
            "registered_owner": None,
        }

    if owner.strip().lower() != submitted_name.strip().lower():
        return {
            "passed": False,
            "error_code": "REGISTRATION_NAME_MISMATCH",
            "message": f"Name mismatch for plate {norm!r}: submitted '{submitted_name}', registered to '{owner}'.",
            "plate_normalised": norm,
            "registered_owner": owner,
        }

    return {
        "passed": True,
        "error_code": None,
        "message": f"Plate {norm!r} confirmed for '{owner}'.",
        "plate_normalised": norm,
        "registered_owner": owner,
    }


if __name__ == "__main__":
    tests = [
        # (plate,            name,                     expect_pass)
        ("MH12AB1234",  "Rahul Sharma",          True),
        ("DL8CAB2345",  "Amit Gupta",             True),
        ("KA01MN3456",  "Deepa Nair",             True),
        ("TN01XY5678",  "Ramesh Krishnan",        True),
        ("GJ01HI6789",  "Hardik Patel",           True),
        ("MH12AB1234",  "Vijay Kulkarni",         False),   # wrong name
        ("DL8CAB2345",  "Priya Mehta",            False),   # wrong name
        ("TN01XY5678",  "Ramesh Kumar",           False),   # partial name
        ("GJ01HI6789",  "Hardik Shah",            False),   # wrong surname
        ("XXUNKNOWN99", "Random Person",          False),   # plate not in DB
    ]

    print(f"{'Plate':<15} {'Name':<30} {'Expected':<10} {'Result'}")
    print("-" * 70)
    all_ok = True
    for plate, name, expect_pass in tests:
        result = validate_registration(plate, name)
        ok = result["passed"] == expect_pass
        all_ok = all_ok and ok
        symbol = "PASS" if ok else "FAIL"
        print(f"[{symbol:^4}] {plate:<13} {name:<30} {'PASS' if expect_pass else 'FAIL':<10} {result['error_code'] or 'OK'}")

    print(f"\n{'All tests passed.' if all_ok else 'Some tests FAILED.'}")
