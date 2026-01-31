#!/usr/bin/env python3
"""
Twitter Mass Delete Script
Delete all tweets from your Twitter/X account using your archive data.

Usage:
    python twitter_mass_delete.py <path_to_tweets.js> [options]

Requirements:
    pip install twikit
"""

import argparse
import asyncio
import json
import os
import re
import sys
from datetime import datetime
from getpass import getpass

try:
    from twikit import Client
except ImportError:
    print("Error: twikit is not installed. Install it with:")
    print("  pip install twikit")
    sys.exit(1)


def parse_archive(archive_path: str) -> list[dict]:
    """
    Parse the tweets.js file from Twitter archive.
    Returns list of tweet objects with 'id' and 'created_at' fields.
    """
    with open(archive_path, 'r', encoding='utf-8') as f:
        content = f.read()

    # Remove the JavaScript variable assignment at the start
    # Format is: window.YTD.tweet.part0 = [...]
    # or: window.YTD.tweets.part0 = [...]
    match = re.search(r'window\.YTD\.tweets?\.part\d+\s*=\s*', content)
    if match:
        content = content[match.end():]

    # Parse the JSON array
    try:
        data = json.loads(content)
    except json.JSONDecodeError as e:
        print(f"Error parsing archive JSON: {e}")
        print("Make sure the file is a valid tweets.js from your Twitter archive.")
        sys.exit(1)

    # Extract tweet info - structure is [{"tweet": {...}}, ...]
    tweets = []
    for item in data:
        if 'tweet' in item:
            tweet = item['tweet']
            tweets.append({
                'id': tweet.get('id_str') or tweet.get('id'),
                'created_at': tweet.get('created_at'),
                'text': tweet.get('full_text', '')[:50]  # Preview text
            })
        elif 'id_str' in item or 'id' in item:
            # Alternate format
            tweets.append({
                'id': item.get('id_str') or item.get('id'),
                'created_at': item.get('created_at'),
                'text': item.get('full_text', '')[:50]
            })

    return tweets


def load_progress(progress_file: str) -> set:
    """Load set of already deleted tweet IDs."""
    if os.path.exists(progress_file):
        with open(progress_file, 'r') as f:
            return set(json.load(f))
    return set()


def save_progress(progress_file: str, deleted_ids: set):
    """Save set of deleted tweet IDs."""
    with open(progress_file, 'w') as f:
        json.dump(list(deleted_ids), f)


async def authenticate(client: Client, cookies_file: str) -> bool:
    """
    Authenticate with Twitter using cookies or login.
    Returns True if authentication successful.
    """
    # Try loading existing cookies
    if os.path.exists(cookies_file):
        print(f"Loading cookies from {cookies_file}...")
        try:
            client.load_cookies(cookies_file)
            print("Cookies loaded successfully.")
            return True
        except Exception as e:
            print(f"Failed to load cookies: {e}")
            print("Will attempt fresh login.")

    # Fresh login
    print("\n--- Twitter Login ---")
    print("Enter your Twitter credentials.")
    print("(Your credentials are sent directly to Twitter, not stored anywhere)")

    username = input("Username or email: ").strip()
    password = getpass("Password: ")

    # Check for 2FA
    totp_secret = None
    has_2fa = input("Do you have 2FA enabled? (y/n): ").strip().lower()
    if has_2fa == 'y':
        totp_secret = input("Enter your TOTP secret (from authenticator app setup): ").strip()

    try:
        await client.login(
            auth_info_1=username,
            password=password,
            totp_secret=totp_secret if totp_secret else None
        )
        print("Login successful!")

        # Save cookies for future use
        client.save_cookies(cookies_file)
        print(f"Cookies saved to {cookies_file}")
        return True

    except Exception as e:
        print(f"Login failed: {e}")
        return False


async def delete_tweets(
    client: Client,
    tweets: list[dict],
    deleted_ids: set,
    progress_file: str,
    delay: float,
    dry_run: bool
) -> tuple[int, int]:
    """
    Delete tweets with rate limiting.
    Returns (success_count, fail_count).
    """
    # Filter out already deleted tweets
    remaining = [t for t in tweets if t['id'] not in deleted_ids]

    if not remaining:
        print("No tweets to delete (all already processed).")
        return 0, 0

    print(f"\nTweets to delete: {len(remaining)}")

    if dry_run:
        print("\n--- DRY RUN MODE ---")
        print("Would delete the following tweets:")
        for i, tweet in enumerate(remaining[:10]):
            print(f"  {i+1}. [{tweet['id']}] {tweet['text']}...")
        if len(remaining) > 10:
            print(f"  ... and {len(remaining) - 10} more")
        return len(remaining), 0

    success_count = 0
    fail_count = 0

    print("\nStarting deletion...")
    start_time = datetime.now()

    for i, tweet in enumerate(remaining):
        tweet_id = tweet['id']

        try:
            await client.delete_tweet(tweet_id)
            deleted_ids.add(tweet_id)
            success_count += 1

            # Progress indicator
            if (i + 1) % 10 == 0 or i == 0:
                elapsed = (datetime.now() - start_time).total_seconds()
                rate = success_count / elapsed if elapsed > 0 else 0
                eta = (len(remaining) - i - 1) / rate if rate > 0 else 0
                print(f"Progress: {i+1}/{len(remaining)} deleted "
                      f"({rate:.1f}/sec, ETA: {eta/60:.1f} min)")

            # Save progress periodically
            if (i + 1) % 50 == 0:
                save_progress(progress_file, deleted_ids)

        except Exception as e:
            fail_count += 1
            error_msg = str(e)

            # Check for rate limiting
            if 'rate' in error_msg.lower() or '429' in error_msg:
                print(f"\nRate limited! Waiting 60 seconds...")
                await asyncio.sleep(60)
                # Retry this tweet
                try:
                    await client.delete_tweet(tweet_id)
                    deleted_ids.add(tweet_id)
                    success_count += 1
                    fail_count -= 1  # Undo the fail count
                except Exception as retry_error:
                    print(f"Retry failed for {tweet_id}: {retry_error}")
            else:
                print(f"Failed to delete {tweet_id}: {error_msg}")

        # Rate limiting delay
        await asyncio.sleep(delay)

    # Final save
    save_progress(progress_file, deleted_ids)

    return success_count, fail_count


async def main():
    parser = argparse.ArgumentParser(
        description="Mass delete tweets using your Twitter archive"
    )
    parser.add_argument(
        'archive',
        help="Path to tweets.js file from your Twitter archive"
    )
    parser.add_argument(
        '--cookies',
        default='cookies.json',
        help="Path to cookies file (default: cookies.json)"
    )
    parser.add_argument(
        '--delay',
        type=float,
        default=1.5,
        help="Delay between deletions in seconds (default: 1.5)"
    )
    parser.add_argument(
        '--dry-run',
        action='store_true',
        help="Preview what would be deleted without actually deleting"
    )
    parser.add_argument(
        '--resume',
        action='store_true',
        help="Resume from previous progress"
    )
    parser.add_argument(
        '--progress-file',
        default='delete_progress.json',
        help="Path to progress file (default: delete_progress.json)"
    )

    args = parser.parse_args()

    # Validate archive path
    if not os.path.exists(args.archive):
        print(f"Error: Archive file not found: {args.archive}")
        sys.exit(1)

    # Parse archive
    print(f"Parsing archive: {args.archive}")
    tweets = parse_archive(args.archive)
    print(f"Found {len(tweets)} tweets in archive")

    if not tweets:
        print("No tweets found in archive.")
        sys.exit(0)

    # Load progress if resuming
    deleted_ids = set()
    if args.resume:
        deleted_ids = load_progress(args.progress_file)
        print(f"Loaded progress: {len(deleted_ids)} tweets already deleted")

    remaining = len(tweets) - len(deleted_ids)
    print(f"Tweets remaining to delete: {remaining}")

    if remaining == 0:
        print("All tweets already deleted!")
        sys.exit(0)

    # Confirmation
    if not args.dry_run:
        print(f"\n{'='*50}")
        print(f"WARNING: This will permanently delete {remaining} tweets!")
        print(f"{'='*50}")
        confirm = input("\nType 'DELETE' to confirm: ").strip()
        if confirm != 'DELETE':
            print("Aborted.")
            sys.exit(0)

    # Initialize client
    client = Client('en-US')

    # Authenticate
    if not args.dry_run:
        if not await authenticate(client, args.cookies):
            print("Authentication failed. Exiting.")
            sys.exit(1)

    # Delete tweets
    success, failed = await delete_tweets(
        client=client,
        tweets=tweets,
        deleted_ids=deleted_ids,
        progress_file=args.progress_file,
        delay=args.delay,
        dry_run=args.dry_run
    )

    # Summary
    print(f"\n{'='*50}")
    print("SUMMARY")
    print(f"{'='*50}")
    if args.dry_run:
        print(f"Would delete: {success} tweets")
    else:
        print(f"Successfully deleted: {success}")
        print(f"Failed: {failed}")
        print(f"Total processed: {len(deleted_ids)}")
    print(f"{'='*50}")


if __name__ == '__main__':
    asyncio.run(main())
