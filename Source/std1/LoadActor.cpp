// Copyright Epic Games, Inc. All Rights Reserved.

#include "LoadActor.h"
#include "Components/StaticMeshComponent.h"

ALoadActor::ALoadActor()
{
	PrimaryActorTick.bCanEverTick = true;
	PrimaryActorTick.bStartWithTickEnabled = true;

	MeshComp = CreateDefaultSubobject<UStaticMeshComponent>(TEXT("MeshComp"));
	SetRootComponent(MeshComp);
	MeshComp->SetMobility(EComponentMobility::Movable);
	MeshComp->SetCollisionEnabled(ECollisionEnabled::NoCollision);
}

void ALoadActor::Tick(float DeltaSeconds)
{
	Super::Tick(DeltaSeconds);

	if (bAnimate)
	{
		AddActorLocalRotation(FRotator(0.f, RotationSpeed * DeltaSeconds, 0.f));
	}

	float Value = Accumulator;
	for (int32 Index = 0; Index < WorkIterations; ++Index)
	{
		const float FIndex = static_cast<float>(Index);
		Value = FMath::Sin(Value + FIndex) * FMath::Sqrt(FIndex + 1.f) + Value * 0.5f;
	}
	Accumulator = FMath::Fmod(Value, 1000.f);
}
