#!/usr/bin/env python3
"""Create the local ResilienceTopologies table and its public gallery index."""

import boto3
from botocore.exceptions import ClientError

ENDPOINT = "http://127.0.0.1:8000"
REGION = "us-east-2"
TABLE = "ResilienceTopologies"


def main():
    resource = boto3.resource(
        "dynamodb",
        endpoint_url=ENDPOINT,
        region_name=REGION,
        aws_access_key_id="local",
        aws_secret_access_key="local",
    )
    client = resource.meta.client
    try:
        client.describe_table(TableName=TABLE)
    except ClientError as error:
        code = error.response.get("Error", {}).get("Code")
        if code != "ResourceNotFoundException":
            raise
    else:
        print(f"Table {TABLE} already exists")
        return

    table = resource.create_table(
        TableName=TABLE,
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "pk", "AttributeType": "S"},
            {"AttributeName": "sk", "AttributeType": "S"},
            {"AttributeName": "gsi1pk", "AttributeType": "S"},
            {"AttributeName": "gsi1sk", "AttributeType": "S"},
        ],
        KeySchema=[
            {"AttributeName": "pk", "KeyType": "HASH"},
            {"AttributeName": "sk", "KeyType": "RANGE"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "PublicGalleryIndex",
                "KeySchema": [
                    {"AttributeName": "gsi1pk", "KeyType": "HASH"},
                    {"AttributeName": "gsi1sk", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
    )
    table.wait_until_exists()
    print(f"Created {TABLE} with PublicGalleryIndex")


if __name__ == "__main__":
    main()
